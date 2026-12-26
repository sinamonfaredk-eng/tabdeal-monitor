
import os
import json
import time
import threading
import urllib.request
import urllib.parse
import urllib.error
from concurrent.futures import ThreadPoolExecutor, as_completed

TABDEAL_API = "https://api1.tabdeal.org/r/fapi/v1/exchangeInfo"
OKX_INSTRUMENTS = "https://www.okx.com/api/v5/public/instruments?instType=SWAP"
OKX_CANDLES = "https://www.okx.com/api/v5/market/candles"

BOT_TOKEN = os.environ["BOT_TOKEN"]
CHANNEL_ID = os.environ["CHANNEL_ID"]

STATE_FILE = "rsi_state.json"

RSI_PERIOD = 14
RSI_LIMIT = 100
OVERBOUGHT = 70
OVERSOLD = 30

MAX_WORKERS = 2
REQUEST_INTERVAL = 0.15

_request_lock = threading.Lock()
_next_request_time = 0.0


def wait_for_request_slot():
    global _next_request_time

    with _request_lock:
        now = time.monotonic()
        wait = max(0, _next_request_time - now)

        if wait:
            time.sleep(wait)

        _next_request_time = time.monotonic() + REQUEST_INTERVAL


def get_json(url):
    for attempt in range(4):
        wait_for_request_slot()

        request = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0"}
        )

        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.loads(response.read().decode("utf-8"))

        except urllib.error.HTTPError as error:
            if error.code == 429 or error.code >= 500:
                if attempt < 3:
                    delay = 2 ** (attempt + 1)
                    print(
                        "HTTP {}. Retrying in {} seconds: {}".format(
                            error.code, delay, url
                        )
                    )
                    time.sleep(delay)
                    continue

            raise

    raise RuntimeError("Request failed after retries: " + url)


def send_telegram(message):
    url = "https://api.telegram.org/bot{}/sendMessage".format(
        BOT_TOKEN
    )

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

    return sorted({
        item["symbol"]
        for item in data["symbols"]
        if item.get("status") == "TRADING"
    })


def get_okx_symbols():
    data = get_json(OKX_INSTRUMENTS)

    if data.get("code") != "0":
        raise RuntimeError("OKX instruments error: " + str(data))

    return {
        item["instId"]
        for item in data["data"]
        if item.get("state") == "live"
        and item.get("settleCcy") == "USDT"
        and item.get("ctType") == "linear"
    }


def calculate_rsi(closes):
    if len(closes) <= RSI_PERIOD:
        raise ValueError("Not enough closed candles for RSI")

    changes = [
        closes[i] - closes[i - 1]
        for i in range(1, len(closes))
    ]

    gains = [max(change, 0) for change in changes]
    losses = [max(-change, 0) for change in changes]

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
    return 100 - (100 / (1 + rs))


def get_rsi(inst_id):
    params = urllib.parse.urlencode({
        "instId": inst_id,
        "bar": "1H",
        "limit": str(RSI_LIMIT)
    })

    url = OKX_CANDLES + "?" + params
    result = get_json(url)

    if result.get("code") != "0":
        raise RuntimeError("OKX candles error: " + str(result))

    candles = result.get("data", [])

    # فقط کندل‌هایی که کاملاً بسته شده‌اند
    closed_candles = [
        candle for candle in candles
        if len(candle) > 8 and candle[8] == "1"
    ]

    # OKX داده‌ها را از جدید به قدیم می‌دهد.
    # برای محاسبه RSI باید ترتیب زمانی قدیمی به جدید باشد.
    closed_candles.sort(key=lambda candle: int(candle[0]))

    closes = [
        float(candle[4])
        for candle in closed_candles
    ]

    return calculate_rsi(closes)


def load_state():
    if not os.path.exists(STATE_FILE):
        return {"zones": {}, "unsupported": []}

    with open(STATE_FILE, "r", encoding="utf-8") as file:
        return json.load(file)


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as file:
        json.dump(state, file, ensure_ascii=False, indent=2)


def split_message(text, limit=3500):
    parts = []
    current = ""

    for line in text.split("\n"):
        if len(current) + len(line) + 1 > limit:
            if current.strip():
                parts.append(current)
            current = ""

        current += line + "\n"

    if current.strip():
        parts.append(current)

    return parts


def check_symbol(tabdeal_symbol, okx_symbols):
    parts = tabdeal_symbol.split("_")

    if len(parts) != 2 or parts[1] != "USDT":
        return tabdeal_symbol, None, "unsupported"

    base = parts[0]
    inst_id = base + "-USDT-SWAP"

    if inst_id not in okx_symbols:
        return tabdeal_symbol, None, "unsupported"

    try:
        rsi = get_rsi(inst_id)
        return tabdeal_symbol, rsi, None

    except Exception as error:
        return tabdeal_symbol, None, str(error)


def main():
    tabdeal_symbols = get_tabdeal_symbols()
    okx_symbols = get_okx_symbols()

    if not tabdeal_symbols:
        raise RuntimeError("No Tabdeal symbols received")

    state = load_state()

    previous_zones = state.get("zones", {})
    previous_unsupported = set(state.get("unsupported", []))

    new_zones = previous_zones.copy()
    unsupported = []
    alerts = []
    errors = []

    success_count = 0

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = [
            executor.submit(
                check_symbol, symbol, okx_symbols
            )
            for symbol in tabdeal_symbols
        ]

        for future in as_completed(futures):
            symbol, rsi, error = future.result()

            if error == "unsupported":
                unsupported.append(symbol)
                continue

            if error:
                errors.append("{}: {}".format(symbol, error))
                continue

            success_count += 1

            if rsi >= OVERBOUGHT:
                zone = "overbought"
            elif rsi <= OVERSOLD:
                zone = "oversold"
            else:
                zone = "neutral"

            old_zone = previous_zones.get(symbol, "neutral")

            if zone != old_zone:
                new_zones[symbol] = zone

                if zone == "overbought":
                    alerts.append(
                        "🔴 {} | RSI: {:.2f} | ورود به ناحیه اشباع خرید".format(
                            symbol, rsi
                        )
                    )

                elif zone == "oversold":
                    alerts.append(
                        "🟢 {} | RSI: {:.2f} | ورود به ناحیه اشباع فروش".format(
                            symbol, rsi
                        )
                    )

            else:
                new_zones[symbol] = zone

    unsupported = sorted(unsupported)

    state["zones"] = new_zones
    state["unsupported"] = unsupported

    if alerts:
        message = "📊 هشدار RSI بازارهای اهرم حرفه‌ای تبدیل\n"
        message += "📡 منبع داده: OKX Futures\n"
        message += "⏱ تایم‌فریم: 1H | دوره RSI: 14\n\n"
        message += "\n".join(sorted(alerts))

        for part in split_message(message):
            send_telegram(part)

    if set(unsupported) != previous_unsupported:
        message = (
            "📋 گزارش پشتیبانی نمادها در OKX Futures\n\n"
            "تعداد بازارهای تبدیل: {}\n"
            "دریافت موفق RSI: {}\n"
            "غیرقابل پشتیبانی در OKX: {}\n"
        ).format(
            len(tabdeal_symbols),
            success_count,
            len(unsupported)
        )

        if unsupported:
            message += "\nنمادهای پشتیبانی‌نشده:\n"
            message += "\n".join(unsupported)

        for part in split_message(message):
            send_telegram(part)

    # خطاهای موقت در گزارش اجرا ثبت می‌شوند،
    # اما وضعیت قبلی RSI این نمادها حفظ می‌شود.
    save_state(state)

    print("RSI monitoring completed.")
    print("Total Tabdeal symbols:", len(tabdeal_symbols))
    print("Successful RSI checks:", success_count)
    print("Unsupported:", len(unsupported))
    print("Temporary errors:", len(errors))
    print("Alerts:", len(alerts))

    if errors:
        print("Some symbols could not be checked:")
        for error in errors:
            print(error)


if __name__ == "__main__":
    main()
