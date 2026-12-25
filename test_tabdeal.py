import urllib.request
import json

url = "https://api1.tabdeal.org/r/fapi/v1/exchangeInfo"

req = urllib.request.Request(
    url,
    headers={"User-Agent": "Mozilla/5.0"}
)

response = urllib.request.urlopen(req, timeout=20)
data = json.loads(response.read().decode("utf-8"))

symbols = data.get("symbols", [])

active = [
    item["symbol"]
    for item in symbols
    if item.get("status") == "TRADING"
]

print("Total active markets:", len(active))
print("\nMARKETS LIST:\n")

for symbol in active:
    print(symbol)