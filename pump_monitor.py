import json
import os
import time
import threading
import urllib.parse
import urllib.request
import urllib.error
from concurrent.futures import ThreadPoolExecutor, as_completed

TABDEAL_API = "https://api1.tabdeal.org/r/fapi/v1/exchangeInfo"
OKX_BASE = "https://www.okx.com"
GATE_BASE = "https://api.gateio.ws/api/v4"

BOT_TOKEN = os.environ["PUMP_BOT_TOKEN"]
CHANNEL_ID = os.environ["PUMP_CHANNEL_ID"]

STATE_FILE = "pump_state.json"
TIMEFRAMES = {5: 2.0, 15: 4.0, 30: 7.0}
CANDLE_LIMIT = 40
VOLUME_CONFIRM_MULTIPLIER = 2.0
MAX_WORKERS = 8
REQUEST_INTERVAL = 0.15
MAX_RETRIES = 4

_request_lock = threading.Lock()
_next_request_time = 0.0


def wait_for_request_slot():
    global _next_request_time
    with _request_lock:
        now = time.monotonic()
        delay = max(0.0, _next_request_time - now)
        if delay:
            time.sleep(delay)
        _next_request_time = time.monotonic() + REQUEST_INTERVAL


def build_url(base, path, params=None):
    query = urllib.parse.urlencode(params or {})
    return base + path + ("?" + query if query else "")


def get_json(url):
    for attempt in range(MAX_RETRIES):
        try:
            wait_for_request_slot()
            request = urllib.request.Request(
                url,
                headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"},
            )
            with urllib.request.urlopen(request, timeout=25) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            retryable = error.code == 429 or 500 <= error.code < 600
            if not retryable or attempt == MAX_RETRIES - 1:
                raise
            time.sleep(2 ** (attempt + 1))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            if attempt == MAX_RETRIES - 1:
                raise
            time.sleep(2 ** (attempt + 1))
    raise RuntimeError("Request failed")


def send_telegram(message):
    url = "https://api.telegram.org/bot{}/sendMessage".format(BOT_TOKEN)
    data = urllib.parse.urlencode({
        "chat_id": CHANNEL_ID,
        "text": message,
        "disable_web_page_preview": "true",
    }).encode("utf-8")
    request = urllib.request.Request(url, data=data)
    with urllib.request.urlopen(request, timeout=30) as response:
        result = json.loads(response.read().decode("utf-8"))
    if not result.get("ok"):
        raise RuntimeError("Telegram send failed: {}".format(result))


def get_tabdeal_symbols():
    data = get_json(TABDEAL_API)
    symbols = sorted({
        item["symbol"]
        for item in data.get("symbols", [])
        if item.get("status") == "TRADING"
        and item.get("symbol", "").endswith("_USDT")
    })
    if not symbols:
        raise RuntimeError("No active Tabdeal USDT futures symbols received")
    return symbols


def get_okx_symbols():
    url = build_url(OKX_BASE, "/api/v5/public/instruments", {"instType": "SWAP"})
    data = get_json(url)
    if data.get("code") != "0":
        raise RuntimeError("OKX instruments error: {}".format(data))
    return {
        item["instId"]
        for item in data.get("data", [])
        if item.get("state") == "live"
        and item.get("settleCcy") == "USDT"
        and item.get("ctType") == "linear"
    }


def get_gate_symbols():
    data = get_json(build_url(GATE_BASE, "/futures/usdt/contracts"))
    if not isinstance(data, list):
        raise RuntimeError("Unexpected Gate.io contracts response")
    return {
        item["name"]
        for item in data
        if item.get("name", "").endswith("_USDT")
        and not item.get("in_delisting", False)
    }


def normalize_candles(candles):
    """Return ascending candles as {timestamp, close, quote_volume}."""
    result = {}
    for candle in candles:
        try:
            ts = int(candle[0])
            close = float(candle[4])
            quote_volume = float(candle[7]) if len(candle) > 7 and candle[7] not in (None, "") else None
            result[ts] = {"t": ts, "c": close, "qv": quote_volume}
        except (TypeError, ValueError, IndexError):
            continue
    return [result[key] for key in sorted(result)]


def get_okx_market_data(inst_id):
    url = build_url(OKX_BASE, "/api/v5/market/candles", {
        "instId": inst_id,
        "bar": "1m",
        "limit": str(CANDLE_LIMIT),
    })
    response = get_json(url)
    if response.get("code") != "0":
        raise RuntimeError("OKX candles error: {}".format(response))
    candles = normalize_candles(response.get("data", []))
    if len(candles) < 31:
        raise RuntimeError("Not enough OKX 1m candles")
    return candles


def get_gate_market_data(contract):
    url = build_url(GATE_BASE, "/futures/usdt/candlesticks", {
        "contract": contract,
        "interval": "1m",
        "limit": str(CANDLE_LIMIT),
    })
    response = get_json(url)
    if not isinstance(response, list):
        raise RuntimeError("Unexpected Gate.io candles response")
    by_time = {}
    for candle in response:
        try:
            ts = int(candle["t"]) * 1000  # Gate.io timestamps are Unix seconds
            close = float(candle["c"])
            quote_volume = float(candle["sum"]) if candle.get("sum") not in (None, "") else None
            by_time[ts] = {"t": ts, "c": close, "qv": quote_volume}
        except (TypeError, ValueError, KeyError):
            continue
    candles = [by_time[key] for key in sorted(by_time)]
    if len(candles) < 31:
        raise RuntimeError("Not enough Gate.io 1m candles")
    return candles


def calculate_changes(candles):
    now_ms = int(time.time() * 1000)
    latest = candles[-1]
    current_price = latest["c"]
    changes = {}
    for minutes, threshold in TIMEFRAMES.items():
        target = now_ms - minutes * 60 * 1000
        previous = None
        for candle in reversed(candles[:-1]):
            if candle["t"] <= target:
                previous = candle
                break
        if previous is None or previous["c"] <= 0:
            continue
        pct = (current_price / previous["c"] - 1.0) * 100.0
        changes[minutes] = {"pct": pct, "threshold": threshold, "hit": pct >= threshold}
    return current_price, changes


def calculate_volume_ratio(candles):
    # Last five 1m candles vs the average of the six preceding 5m blocks.
    if len(candles) < 35:
        return None
    recent = candles[-5:]
    previous_30 = candles[-35:-5]
    recent_values = [c["qv"] for c in recent]
    previous_values = [c["qv"] for c in previous_30]
    if any(v is None for v in recent_values + previous_values):
        return None
    recent_total = sum(recent_values)
    blocks = [sum(previous_values[i:i + 5]) for i in range(0, 30, 5)]
    baseline = sum(blocks) / len(blocks) if blocks else 0
    if baseline <= 0:
        return None
    return recent_total / baseline


def load_state():
    if not os.path.exists(STATE_FILE):
        return {"alerts": {}}
    with open(STATE_FILE, "r", encoding="utf-8") as file:
        state = json.load(file)
    if not isinstance(state, dict):
        raise RuntimeError("Invalid pump state file")
    state.setdefault("alerts", {})
    return state


def save_state(state):
    temp = STATE_FILE + ".tmp"
    with open(temp, "w", encoding="utf-8") as file:
        json.dump(state, file, ensure_ascii=False, indent=2, sort_keys=True)
    os.replace(temp, STATE_FILE)


def format_volume_status(ratio):
    if ratio is None:
        return "⚪ حجم: داده کافی برای تأیید در دسترس نیست"
    if ratio >= VOLUME_CONFIRM_MULTIPLIER:
        increase = (ratio - 1.0) * 100.0
        return "🟢 حجم تأییدشده: {:.2f} برابر میانگین (افزایش {:.0f}٪)".format(ratio, increase)
    return "🟠 حجم تأییدنشده: {:.2f} برابر میانگین ۵ دقیقه‌ای".format(ratio)


def split_message(message, limit=3500):
    chunks = []
    current = ""
    for line in message.split("\n"):
        addition = line + "\n"
        if current and len(current) + len(addition) > limit:
            chunks.append(current.rstrip())
            current = ""
        current += addition
    if current.strip():
        chunks.append(current.rstrip())
    return chunks


def check_symbol(symbol, okx_symbols, gate_symbols):
    base = symbol[:-5] if symbol.endswith("_USDT") else ""
    if not base:
        return symbol, None, None, "unsupported"
    candidates = []
    okx_id = base + "-USDT-SWAP"
    if okx_symbols is not None and okx_id in okx_symbols:
        candidates.append(("OKX", okx_id))
    if gate_symbols is not None and symbol in gate_symbols:
        candidates.append(("Gate.io", symbol))

    errors = []
    for provider, market_id in candidates:
        try:
            candles = get_okx_market_data(market_id) if provider == "OKX" else get_gate_market_data(market_id)
            price, changes = calculate_changes(candles)
            volume_ratio = calculate_volume_ratio(candles)
            return symbol, {
                "price": price,
                "changes": changes,
                "volume_ratio": volume_ratio,
                "provider": provider,
            }, None, None
        except Exception as error:
            errors.append("{}: {}".format(provider, error))
    if candidates:
        return symbol, None, None, " | ".join(errors)
    if okx_symbols is None or gate_symbols is None:
        return symbol, None, None, "Could not verify exchange coverage"
    return symbol, None, None, "unsupported"


def main():
    symbols = get_tabdeal_symbols()
    state = load_state()
    previous_alerts = state.get("alerts", {})
    new_alerts = dict(previous_alerts)

    try:
        okx_symbols = get_okx_symbols()
        okx_error = None
    except Exception as error:
        okx_symbols = None
        okx_error = str(error)

    try:
        gate_symbols = get_gate_symbols()
        gate_error = None
    except Exception as error:
        gate_symbols = None
        gate_error = str(error)

    if okx_symbols is None and gate_symbols is None:
        raise RuntimeError("Both market providers failed. OKX: {}; Gate.io: {}".format(okx_error, gate_error))

    alert_lines = []
    errors = []
    unsupported = []
    checked = 0
    providers = {"OKX": 0, "Gate.io": 0}

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = [executor.submit(check_symbol, s, okx_symbols, gate_symbols) for s in symbols]
        for future in as_completed(futures):
            symbol, data, _, error = future.result()
            if error == "unsupported":
                unsupported.append(symbol)
                continue
            if error:
                errors.append("{}: {}".format(symbol, error))
                continue
            checked += 1
            providers[data["provider"]] += 1

            old_symbol_state = previous_alerts.get(symbol, {})
            symbol_state = dict(old_symbol_state)
            triggered = []
            for minutes, result in data["changes"].items():
                key = str(minutes)
                was_active = bool(old_symbol_state.get(key, False))
                if result["hit"]:
                    if not was_active:
                        triggered.append((minutes, result["pct"]))
                    symbol_state[key] = True
                else:
                    symbol_state[key] = False
            new_alerts[symbol] = symbol_state

            if triggered:
                volume_text = format_volume_status(data["volume_ratio"])
                lines = [
                    "🚨 افزایش غیرعادی قیمت | {}".format(symbol.replace("_", "/")),
                    "💰 قیمت فعلی: {}".format(format(data["price"], ".10g")),
                ]
                for minutes, pct in sorted(triggered):
                    lines.append("📈 رشد {} دقیقه‌ای: +{:.2f}٪ (آستانه: {:.0f}٪)".format(
                        minutes, pct, TIMEFRAMES[minutes]
                    ))
                lines.extend([volume_text, "📡 منبع قیمت: {} | بازار فیوچرز".format(data["provider"])])
                alert_lines.append("\n".join(lines))

    # Keep state for symbols that remain listed; do not erase state on temporary data errors.
    current = set(symbols)
    new_alerts = {s: v for s, v in new_alerts.items() if s in current}

    if alert_lines:
        message = "⚡ هشدار رصد پامپ بازار فیوچرز تبدیل\n\n" + "\n\n──────────────\n\n".join(sorted(alert_lines))
        for part in split_message(message):
            send_telegram(part)

    state["alerts"] = new_alerts
    save_state(state)

    print("Pump monitoring completed.")
    print("Total Tabdeal USDT futures symbols:", len(symbols))
    print("Successfully checked:", checked)
    print("OKX:", providers["OKX"])
    print("Gate.io:", providers["Gate.io"])
    print("Unsupported:", len(unsupported))
    print("Alerts:", len(alert_lines))
    print("Errors:", len(errors))
    if okx_error:
        print("OKX instruments error:", okx_error)
    if gate_error:
        print("Gate.io instruments error:", gate_error)
    if errors:
        print("Some symbols could not be checked:")
        for error in errors[:50]:
            print(error)


if __name__ == "__main__":
    main()
