import urllib.request
import urllib.parse
import json
import config

url = "https://api.telegram.org/bot{}/sendMessage".format(
    config.BOT_TOKEN
)

data = urllib.parse.urlencode({
    "chat_id": config.CHANNEL_ID,
    "text": "✅ اتصال ربات مانیتورینگ به کانال برقرار شد!"
}).encode("utf-8")

req = urllib.request.Request(url, data=data)

try:
    response = urllib.request.urlopen(req, timeout=20)
    result = json.loads(response.read().decode("utf-8"))

    if result.get("ok"):
        print("Message sent successfully!")
    else:
        print("Telegram error:", result)

except Exception as e:
    print("Error:", e)