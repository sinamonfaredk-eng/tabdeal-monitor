
import json
import time
import urllib.parse
import urllib.request
import urllib.error

BASE_URL = "https://api.gateio.ws/api/v4"

UNMATCHED = [
    "ACE_USDT", "AIN_USDT", "AIO_USDT", "ARIA_USDT",
    "BMT_USDT", "BRENTOIL_USDT", "CAKE_USDT", "CLANKER_USDT",
    "COPPER_USDT", "DRIFT_USDT", "HEMI_USDT", "JASMY_USDT",
    "KAS_USDT", "LUNC_USDT", "NATGAS_USDT", "NDX100_USDT",
    "PAXG_USDT", "PROM_USDT", "Q_USDT", "RUNE_USDT",
    "SILVER_USDT", "SP500_USDT", "TUT_USDT", "UAI_USDT",
    "XAUT_USDT", "XMR_USDT"
]


def get_json(path, params=None):
    query = urllib.parse.urlencode(params or {})
    url = BASE_URL + path + ("?" + query if query else "")

    for attempt in range(4):
        try:
            request = urllib.request.Request(
                url,
                headers={
                    "Accept": "application/json",
                    "User-Agent": "Mozilla/5.0"
                }
            )

            with urllib.request.urlopen(request, timeout=30) as response:
                return json.loads(response.read().decode("utf-8"))

        except urllib.error.HTTPError as error:
            if error.code not in (429, 500, 502, 503, 504) or attempt == 3:
                raise
            time.sleep(2 ** (attempt + 1))

        except Exception:
            if attempt == 3:
                raise
            time.sleep(2 ** (attempt + 1))


def main():
    print("Checking Gate.io USDT futures contracts...")

    contracts = get_json("/futures/usdt/contracts")

    if not isinstance(contracts, list):
        raise RuntimeError("Unexpected contracts response")

    available = {
        item["name"]
        for item in contracts
        if item.get("name")
        and not item.get("in_delisting", False)
    }

    print("Available USDT futures contracts:", len(available))
    print("\n========== RESULTS ==========")

    success = []
    unavailable = []
    failed = []

    for symbol in UNMATCHED:
        if symbol not in available:
            unavailable.append(symbol)
            print(symbol, "| NOT AVAILABLE")
            continue

        try:
            candles = get_json(
                "/futures/usdt/candlesticks",
                {
                    "contract": symbol,
                    "interval": "1h",
                    "limit": 100
                }
            )

            if not isinstance(candles, list):
                raise RuntimeError("Unexpected candle response")

            now = int(time.time())

            closed = [
                candle for candle in candles
                if int(candle["t"]) + 3600 <= now
                and candle.get("c") is not None
            ]

            if len(closed) < 15:
                raise RuntimeError(
                    "Not enough closed candles: {}".format(len(closed))
                )

            success.append(symbol)
            print(
                symbol,
                "| Closed 1H candles:",
                len(closed),
                "| OK"
            )

        except Exception as error:
            failed.append(symbol)
            print(symbol, "| ERROR:", str(error))

        time.sleep(0.3)

    print("\n========== SUMMARY ==========")
    print("Total tested:", len(UNMATCHED))
    print("Successfully supported:", len(success))
    print("Unavailable:", len(unavailable))
    print("Failed:", len(failed))

    print("\nSupported:", ", ".join(success))
    print("Unavailable:", ", ".join(unavailable))
    print("Failed:", ", ".join(failed))


if __name__ == "__main__":
    main()
