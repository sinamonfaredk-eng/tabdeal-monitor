
import os
import json
import urllib.request
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed

TABDEAL_API = "https://api1.tabdeal.org/r/fapi/v1/exchangeInfo"
BINANCE_INFO = "https://fapi1.binance.com/fapi/v1/exchangeInfo"
BINANCE_KLINES = "https://fapi1.binance.com/fapi/v1/klines"

BOT_TOKEN = os.environ["BOT_TOKEN"]
CHANNEL_ID = os.environ["CHANNEL_ID"]

STATE_FILE = "rsi_state.json"
RSI_PERIOD = 14
RSI_INTERVAL = "1h"
RSI_LIMIT = 101
OVERBOUGHT = 70
OVERSOLD = 30


def get_json(url):
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0"}
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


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


def get_binance_symbols():
    data = get_json(BINANCE_INFO)

    return {
        item["symbol"]
        for item in data["symbols"]
        if item.get("status") == "TRADING"
        and item.get("quoteAsset") == "USDT"
    }


def calculate_rsi(closes):
    if len(closes) <= RSI_PERIOD:
        raise ValueError("Not enough candles for RSI")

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


def get_rsi(symbol):
    url = (
        BINANCE_KLINES
        + "?symbol={}&interval={}&limit={}".format(
            symbol, RSI_INTERVAL, RSI_LIMIT
        )
    )

    candles = get_json(url)

    # آخرین کندل هنوز بسته نشده؛ بنابراین حذف می‌شود.
    closed_candles = candles[:-1]

    closes = [float(candle[4]) for candle in closed_candles]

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
            parts.append(current)
            current = ""

        current += line + "\n"

    if current.strip():
        parts.append(current)

    return parts


def check_symbol(tabdeal_symbol, binance_symbols):
    binance_symbol = tabdeal_symbol.replace("_", "")

    if binance_symbol not in binance_symbols:
        return tabdeal_symbol, None, "unsupported"

    try:
        rsi = get_rsi(binance_symbol)
        return tabdeal_symbol, rsi, None
    except Exception as error:
        return tabdeal_symbol, None, str(error)


def main():
    tabdeal_symbols = get_tabdeal_symbols()
    binance_symbols = get_binance_symbols()

    if not tabdeal_symbols:
        raise RuntimeError("No Tabdeal symbols received")

    state = load_state()
    previous_zones = state.get("zones", {})
    previous_unsupported = set(state.get("unsupported", []))

    new_zones = previous_zones.copy()
    unsupported = []
    alerts = []
    errors = []

    with ThreadPoolExecutor(max_workers=5) as executor:
        futures = [
            executor.submit(
                check_symbol, symbol, binance_symbols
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
        message += "⏱ تایم‌فریم: 1H | دوره RSI: 14\n\n"
        message += "\n".join(sorted(alerts))

        for part in split_message(message):
            send_telegram(part)

    if set(unsupported) != previous_unsupported:
        message = (
            "📋 گزارش پشتیبانی نمادها در Binance Futures\n\n"
            "تعداد بازارهای تبدیل: {}\n"
            "قابل بررسی در بایننس: {}\n"
            "غیرقابل بررسی در بایننس: {}\n\n"
        ).format(
            len(tabdeal_symbols),
            len(tabdeal_symbols) - len(unsupported),
            len(unsupported)
        )

        if unsupported:
            message += "نمادهای پشتیبانی‌نشده:\n"
            message += "\n".join(unsupported)

        for part in split_message(message):
            send_telegram(part)

    save_state(state)

    print("RSI monitoring completed.")
    print("Total Tabdeal symbols:", len(tabdeal_symbols))
    print("Unsupported:", len(unsupported))
    print("Alerts:", len(alerts))
    print("Errors:", len(errors))

    if errors:
        print("Some symbols could not be checked:")
        for error in errors:
            print(error)


if __name__ == "__main__":
    main()
