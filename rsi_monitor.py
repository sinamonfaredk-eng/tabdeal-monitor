
import os
import json
import time
import urllib.request
import urllib.parse
import urllib.error
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

TABDEAL_API = "https://api1.tabdeal.org/r/fapi/v1/exchangeInfo"
OKX_BASE = "https://www.okx.com"
GATE_BASE = "https://api.gateio.ws/api/v4"

BOT_TOKEN = os.environ["BOT_TOKEN"]
CHANNEL_ID = os.environ["CHANNEL_ID"]

STATE_FILE = "rsi_state.json"
RSI_PERIOD = 14
CANDLE_LIMIT = 100
OVERBOUGHT = 70
OVERSOLD = 30

MAX_WORKERS = 8
REQUEST_INTERVAL = 0.20
MAX_RETRIES = 4

_request_lock = threading.Lock()
_next_request_time = 0.0


def wait_for_request_slot():
    global _next_request_time
    with _request_lock:
        now = time.monotonic()
        wait = max(0.0, _next_request_time - now)
        if wait:
            time.sleep(wait)
        _next_request_time = time.monotonic() + REQUEST_INTERVAL


def get_json(url):
    for attempt in range(MAX_RETRIES):
        try:
            wait_for_request_slot()
            request = urllib.request.Request(
                url,
                headers={
                    "User-Agent": "Mozilla/5.0",
                    "Accept": "application/json"
                }
            )
            with urllib.request.urlopen(request, timeout=30) as response:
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


def build_url(base, path, params=None):
    query = urllib.parse.urlencode(params or {})
    return base + path + ("?" + query if query else "")


def send_telegram(message):
    url = "https://api.telegram.org/bot{}/sendMessage".format(BOT_TOKEN)
    data = urllib.parse.urlencode({
        "chat_id": CHANNEL_ID,
        "text": message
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
        for item in data["symbols"]
        if item.get("status") == "TRADING"
    })

    if not symbols:
        raise RuntimeError("No active Tabdeal symbols received")

    return symbols


def get_okx_symbols():
    url = build_url(
        OKX_BASE,
        "/api/v5/public/instruments",
        {"instType": "SWAP"}
    )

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
    url = build_url(GATE_BASE, "/futures/usdt/contracts")
    data = get_json(url)

    if not isinstance(data, list):
        raise RuntimeError("Unexpected Gate.io contracts response")

    return {
        item["name"]
        for item in data
        if item.get("name", "").endswith("_USDT")
        and not item.get("in_delisting", False)
    }


def calculate_rsi(closes):
    if len(closes) <= RSI_PERIOD:
        raise ValueError("Not enough candles for RSI")

    changes = [
        closes[i] - closes[i - 1]
        for i in range(1, len(closes))
    ]

    gains = [max(change, 0.0) for change in changes]
    losses = [max(-change, 0.0) for change in changes]

    avg_gain = sum(gains[:RSI_PERIOD]) / RSI_PERIOD
    avg_loss = sum(losses[:RSI_PERIOD]) / RSI_PERIOD

    for i in range(RSI_PERIOD, len(gains)):
        avg_gain = (
            avg_gain * (RSI_PERIOD - 1) + gains[i]
        ) / RSI_PERIOD

        avg_loss = (
            avg_loss * (RSI_PERIOD - 1) + losses[i]
        ) / RSI_PERIOD

    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0

    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


# دریافت کندل‌های OKX شامل کندل باز
def get_okx_closes(inst_id):
    url = build_url(
        OKX_BASE,
        "/api/v5/market/candles",
        {
            "instId": inst_id,
            "bar": "1H",
            "limit": str(CANDLE_LIMIT)
        }
    )

    result = get_json(url)

    if result.get("code") != "0":
        raise RuntimeError("OKX candle error: {}".format(result))

    candles = result.get("data", [])
    now_ms = int(time.time() * 1000)

    valid = {}

    for candle in candles:
        if len(candle) < 5:
            continue

        timestamp = int(candle[0])

        if timestamp > now_ms:
            continue

        # کندل‌های بسته و کندل یک‌ساعته در حال تشکیل
        if len(candle) >= 9:
            if candle[8] not in ("0", "1"):
                continue

        valid[timestamp] = float(candle[4])

    closes = [
        valid[timestamp]
        for timestamp in sorted(valid)
    ]

    if len(closes) < RSI_PERIOD + 1:
        raise ValueError("Not enough OKX candles")

    return closes


# دریافت کندل‌های Gate.io شامل کندل باز
def get_gate_closes(contract):
    url = build_url(
        GATE_BASE,
        "/futures/usdt/candlesticks",
        {
            "contract": contract,
            "interval": "1h",
            "limit": str(CANDLE_LIMIT)
        }
    )

    candles = get_json(url)

    if not isinstance(candles, list):
        raise RuntimeError("Unexpected Gate.io candle response")

    now = int(time.time())

    valid = {}

    for candle in candles:
        timestamp = int(candle["t"])

        if timestamp > now:
            continue

        if candle.get("c") is None:
            continue

        # کندل باز نیز در محاسبه وارد می‌شود
        valid[timestamp] = float(candle["c"])

    closes = [
        valid[timestamp]
        for timestamp in sorted(valid)
    ]

    if len(closes) < RSI_PERIOD + 1:
        raise ValueError("Not enough Gate.io candles")

    return closes


def check_symbol(tabdeal_symbol, okx_symbols, gate_symbols):
    parts = tabdeal_symbol.split("_")

    if len(parts) != 2 or parts[1] != "USDT":
        return tabdeal_symbol, None, None, "unsupported"

    base = parts[0]
    okx_id = base + "-USDT-SWAP"
    gate_id = tabdeal_symbol

    candidates = []

    if okx_symbols is not None and okx_id in okx_symbols:
        candidates.append(("OKX", okx_id))

    if gate_symbols is not None and gate_id in gate_symbols:
        candidates.append(("Gate.io", gate_id))

    errors = []

    for provider, market_id in candidates:
        try:
            if provider == "OKX":
                closes = get_okx_closes(market_id)
            else:
                closes = get_gate_closes(market_id)

            rsi = calculate_rsi(closes)

            return tabdeal_symbol, rsi, provider, None

        except Exception as error:
            errors.append("{}: {}".format(provider, error))

    if candidates:
        return tabdeal_symbol, None, None, " | ".join(errors)

    if okx_symbols is None or gate_symbols is None:
        return (
            tabdeal_symbol, None, None,
            "Could not verify exchange coverage"
        )

    return tabdeal_symbol, None, None, "unsupported"


def load_state():
    if not os.path.exists(STATE_FILE):
        return {"zones": {}, "unsupported": []}

    with open(STATE_FILE, "r", encoding="utf-8") as file:
        state = json.load(file)

    if not isinstance(state, dict):
        raise RuntimeError("Invalid RSI state file")

    state.setdefault("zones", {})
    state.setdefault("unsupported", [])

    return state


def save_state(state):
    temporary_file = STATE_FILE + ".tmp"

    with open(temporary_file, "w", encoding="utf-8") as file:
        json.dump(state, file, ensure_ascii=False, indent=2)

    os.replace(temporary_file, STATE_FILE)


def split_message(message, limit=3500):
    parts = []
    current = ""

    for line in message.split("\n"):
        addition = line + "\n"

        if current and len(current) + len(addition) > limit:
            parts.append(current.rstrip())
            current = ""

        current += addition

    if current.strip():
        parts.append(current.rstrip())

    return parts


def main():
    tabdeal_symbols = get_tabdeal_symbols()
    state = load_state()

    previous_zones = state.get("zones", {})
    previous_unsupported = set(state.get("unsupported", []))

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
        raise RuntimeError(
            "Both exchange instrument lists failed. "
            "State was not changed. OKX: {}; Gate.io: {}".format(
                okx_error, gate_error
            )
        )

    current_set = set(tabdeal_symbols)

    new_zones = {
        symbol: zone
        for symbol, zone in previous_zones.items()
        if symbol in current_set
    }

    alerts = []
    unsupported = []
    errors = []

    provider_counts = {
        "OKX": 0,
        "Gate.io": 0
    }

    checked = 0

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = [
            executor.submit(
                check_symbol,
                symbol,
                okx_symbols,
                gate_symbols
            )
            for symbol in tabdeal_symbols
        ]

        for future in as_completed(futures):
            symbol, rsi, provider, error = future.result()

            if error == "unsupported":
                unsupported.append(symbol)
                continue

            if error:
                errors.append("{}: {}".format(symbol, error))
                continue

            checked += 1
            provider_counts[provider] += 1

            if rsi >= OVERBOUGHT:
                zone = "overbought"
            elif rsi <= OVERSOLD:
                zone = "oversold"
            else:
                zone = "neutral"

            old_zone = previous_zones.get(symbol, "neutral")
            new_zones[symbol] = zone

            if zone != old_zone:
                if zone == "overbought":
                    alerts.append(
                        "🔴 {} | RSI: {:.2f} | اشباع خرید | {}".format(
                            symbol, rsi, provider
                        )
                    )

                elif zone == "oversold":
                    alerts.append(
                        "🟢 {} | RSI: {:.2f} | اشباع فروش | {}".format(
                            symbol, rsi, provider
                        )
                    )

    unsupported = sorted(unsupported)

    if alerts:
        message = (
            "📊 هشدار RSI بازارهای اهرم حرفه‌ای تبدیل\n"
            "⏱ تایم‌فریم: 1H | دوره RSI: 14\n"
            "⚡ محاسبه: زنده با کندل در حال تشکیل\n\n"
            + "\n".join(sorted(alerts))
        )

        for part in split_message(message):
            send_telegram(part)

    if not errors:
        state["unsupported"] = unsupported

        if set(unsupported) != previous_unsupported:
            message = (
                "📋 گزارش پوشش بازارهای اهرم حرفه‌ای تبدیل\n\n"
                "کل بازارهای فعال: {}\n"
                "بررسی موفق: {}\n"
                "از OKX: {}\n"
                "از Gate.io: {}\n"
                "بدون پوشش: {}\n"
            ).format(
                len(tabdeal_symbols),
                checked,
                provider_counts["OKX"],
                provider_counts["Gate.io"],
                len(unsupported)
            )

            if unsupported:
                message += "\nنمادهای بدون پوشش:\n"
                message += "\n".join(unsupported)

            for part in split_message(message):
                send_telegram(part)

    state["zones"] = new_zones
    save_state(state)

    print("RSI monitoring completed.")
    print("Total Tabdeal symbols:", len(tabdeal_symbols))
    print("Successfully checked:", checked)
    print("OKX:", provider_counts["OKX"])
    print("Gate.io:", provider_counts["Gate.io"])
    print("Unsupported:", len(unsupported))
    print("Alerts:", len(alerts))
    print("Errors:", len(errors))

    if okx_error:
        print("OKX instrument-list error:", okx_error)

    if gate_error:
        print("Gate.io instrument-list error:", gate_error)

    if errors:
        print("Some symbols could not be checked:")
        for error in errors:
            print(error)


if __name__ == "__main__":
    main()
