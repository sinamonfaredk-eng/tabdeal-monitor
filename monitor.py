
import os
import json
import urllib.request
import urllib.parse

API_URL = "https://api1.tabdeal.org/r/fapi/v1/exchangeInfo"
BOT_TOKEN = os.environ["BOT_TOKEN"]
CHANNEL_ID = os.environ["CHANNEL_ID"]

STATE_FILE = "symbols.json"


def get_symbols():
    req = urllib.request.Request(
        API_URL,
        headers={"User-Agent": "Mozilla/5.0"}
    )

    with urllib.request.urlopen(req, timeout=30) as response:
        data = json.loads(response.read().decode("utf-8"))

    return sorted([
        item["symbol"]
        for item in data["symbols"]
        if item.get("status") == "TRADING"
    ])


def send_telegram(message):
    url = "https://api.telegram.org/bot{}/sendMessage".format(
        BOT_TOKEN
    )

    data = urllib.parse.urlencode({
        "chat_id": CHANNEL_ID,
        "text": message
    }).encode("utf-8")

    req = urllib.request.Request(url, data=data)

    with urllib.request.urlopen(req, timeout=30) as response:
        result = json.loads(response.read().decode("utf-8"))

    if not result.get("ok"):
        raise RuntimeError("Telegram send failed: {}".format(result))


def main():
    current = get_symbols()

    if not current:
        raise RuntimeError("No active symbols received")

    previous = []

    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r", encoding="utf-8") as file:
            previous = json.load(file)

    added = sorted(set(current) - set(previous))
    removed = sorted(set(previous) - set(current))

    if not previous:
        status = "📌 اولین بررسی؛ فهرست اولیه ذخیره شد."
    elif added or removed:
        status = "🚨 تغییر در بازارهای اهرم حرفه‌ای!"
    else:
        status = "✅ تغییری نسبت به بررسی قبلی ثبت نشد."

    report = (
        "📊 گزارش بازارهای اهرم حرفه‌ای تبدیل\n\n"
        "تعداد بازارهای فعال: {}\n\n"
        "{}\n\n"
        "فهرست کامل بازارها:\n{}".format(
            len(current),
            status,
            ", ".join(current)
        )
    )

    send_telegram(report)

    if added or removed:
        changes = "🔔 تغییرات بازارها\n\n"

        if added:
            changes += "➕ بازارهای اضافه‌شده:\n"
            changes += "\n".join(added) + "\n\n"

        if removed:
            changes += "➖ بازارهای حذف‌شده:\n"
            changes += "\n".join(removed)

        send_telegram(changes)

    with open(STATE_FILE, "w", encoding="utf-8") as file:
        json.dump(current, file, ensure_ascii=False, indent=2)

    print("Monitoring completed.")
    print("Active markets:", len(current))
    print("Added:", added)
    print("Removed:", removed)


if __name__ == "__main__":
    main()
