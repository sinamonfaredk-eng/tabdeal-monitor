
import json
import time
import urllib.parse
import urllib.request
import urllib.error

BASE_URL = "https://api.bybit.com"

UNMATCHED = [
    "ACE_USDT", "AIN_USDT", "AIO_USDT", "ARIA_USDT",
    "BMT_USDT", "BRENTOIL_USDT", "CAKE_USDT", "CLANKER_USDT",
    "COPPER_USDT", "DRIFT_USDT", "HEMI_USDT", "JASMY_USDT",
    "KAS_USDT", "LUNC_USDT", "NATGAS_USDT", "NDX100_USDT",
    "PAXG_USDT", "PROM_USDT", "Q_USDT", "RUNE_USDT",
    "SILVER_USDT", "SP500_USDT", "TUT_USDT", "UAI_USDT",
    "XAUT_USDT", "XMR_USDT"
]


def get_json(path, params):
    url = BASE_URL + path + "?" + urllib.parse.urlencode(params)

    for attempt in range(4):
        try:
            request = urllib.request.Request(
                url,
                headers={"User-Agent": "Mozilla/5.0"}
            )
            with urllib.request.urlopen(request, timeout=30) as response:
                data = json.loads(response.read().decode("utf-8"))

            if data.get("retCode") != 0:
                raise RuntimeError(str(data))

            return data

        except Exception:
            if attempt == 3:
                raise
            time.sleep(2 ** (attempt + 1))


def get_instruments():
    instruments = {}
    cursor = ""

    while True:
        params = {
            "category": "linear",
            "limit": 1000
        }

        if cursor:
            params["cursor"] = cursor

        data = get_json("/v5/market/instruments-info", params)

        for item in data["result"]["list"]:
            if (
                item.get("status") == "Trading"
                and item.get("settleCoin") == "USDT"
            ):
                instruments[item["symbol"]] = item

        cursor = data["result"].get("nextPageCursor", "")

        if not cursor:
            break

    return instruments


def test_candles(symbol):
    data = get_json(
        "/v5/market/kline",
        {
            "category": "linear",
            "symbol": symbol,
            "interval": "60",
            "limit": "100"
        }
    )

    candles = data["result"]["list"]
    now_ms = int(time.time() * 1000)

    closed = [
        candle for candle in candles
        if int(candle[0]) + 60 * 60 * 1000 <= now_ms
    ]

    return len(closed)


def main():
    print("Checking Bybit USDT futures markets...")

    instruments = get_instruments()

    print("Available Bybit USDT contracts:", len(instruments))
    print("\n========== RESULTS ==========")

    success = []
    failed = []
    unavailable = []

    for tabdeal_symbol in UNMATCHED:
        bybit_symbol = tabdeal_symbol.replace("_", "")

        if bybit_symbol not in instruments:
            unavailable.append(tabdeal_symbol)
            print(tabdeal_symbol, "| NOT AVAILABLE")
            continue

        try:
            count = test_candles(bybit_symbol)

            if count >= 15:
                success.append(tabdeal_symbol)
                print(
                    tabdeal_symbol,
                    "| Bybit:", bybit_symbol,
                    "| Closed 1H candles:", count,
                    "| OK"
                )
            else:
                failed.append(tabdeal_symbol)
                print(tabdeal_symbol, "| Not enough closed candles:", count)

        except Exception as error:
            failed.append(tabdeal_symbol)
            print(tabdeal_symbol, "| ERROR:", error)

        time.sleep(0.25)

    print("\n========== SUMMARY ==========")
    print("Total tested:", len(UNMATCHED))
    print("Successfully supported:", len(success))
    print("Unavailable:", len(unavailable))
    print("Failed:", len(failed))

    print("\nSupported symbols:", ", ".join(success))
    print("Unavailable symbols:", ", ".join(unavailable))
    print("Failed symbols:", ", ".join(failed))


if __name__ == "__main__":
    main()
