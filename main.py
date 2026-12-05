import os
import json
import re
import hashlib
from datetime import datetime, timedelta
from telegram import Bot
from telegram.constants import ParseMode

def extract_time(text):
    match = re.search(r"#(\d{1,2}:\d{2})", text)
    if match:
        return match.group(1)
    return None

def extract_order(text, order_mapping):
    for order_num, tags in order_mapping.items():
        for tag in tags:
            if tag in text.lower():
                return int(order_num)
    return 1

def clean_text(text, config):
    if not config.get("cleanup_tags", True):
        return text
    clean = text
    for day, tags in config["days_mapping"].items():
        for tag in tags:
            clean = re.sub(re.escape(tag), "", clean, flags=re.IGNORECASE)
    clean = re.sub(r"#\d{1,2}:\d{2}", "", clean)
    for order_num, tags in config["order_mapping"].items():
        for tag in tags:
            clean = re.sub(re.escape(tag), "", clean, flags=re.IGNORECASE)
    clean = re.sub(r"\s+", " ", clean).strip()
    clean = re.sub(r"\n\s*\n", "\n\n", clean)
    return clean

def get_text_hash(text):
    return hashlib.md5(text.encode("utf-8")).hexdigest()

async def main():
    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN")
    source_channel_id = int(os.environ.get("SOURCE_CHANNEL_ID"))
    target_channel_id = int(os.environ.get("TARGET_CHANNEL_ID"))

    if not bot_token or not source_channel_id or not target_channel_id:
        print("Ошибка: не найдены необходимые переменные окружения")
        return

    with open("config.json", "r", encoding="utf-8") as f:
        config = json.load(f)

    if os.path.exists("posts.json"):
        with open("posts.json", "r", encoding="utf-8") as f:
            state = json.load(f)
    else:
        state = {"published_posts": {}, "history": []}

    bot = Bot(token=bot_token)
    
    now = datetime.utcnow() + timedelta(hours=3)
    today = now.strftime("%A").lower()
    current_week = now.isocalendar()[1]

    print(f"Today is {today}, week {current_week}, time: {now.strftime('%H:%M')}")

    day_tags = config["days_mapping"].get(today, [])
    
    updates = await bot.get_updates(timeout=30)
    
    today_posts = []
    for update in updates:
        msg = update.message or update.edited_message
        if msg and msg.chat_id == source_channel_id:
            text = msg.text or msg.caption or ""
            message_id = msg.message_id

            has_day_tag = any(tag in text.lower() for tag in day_tags)
            if not has_day_tag:
                continue

            post_time = extract_time(text)
            if not post_time:
                continue

            order = extract_order(text, config["order_mapping"])
            text_hash = get_text_hash(text)
            
            photo_id = None
            if msg.photo:
                photo_id = msg.photo[-1].file_id

            today_posts.append({
                "id": message_id,
                "text": text,
                "time": post_time,
                "order": order,
                "hash": text_hash,
                "photo": photo_id
            })

    today_posts.sort(key=lambda x: (x["time"], x["order"]))

    published_count = 0
    for post in today_posts:
        post_id = str(post["id"])
        
        if post_id in state["published_posts"]:
            saved = state["published_posts"][post_id]
            if saved.get("week") == current_week and saved.get("hash") == post["hash"]:
                continue

        clean_text_result = clean_text(post["text"], config)
        
        try:
            if post["photo"]:
                msg = await bot.send_photo(
                    chat_id=target_channel_id,
                    photo=post["photo"],
                    caption=clean_text_result,
                    parse_mode=ParseMode.HTML
                )
            else:
                msg = await bot.send_message(
                    chat_id=target_channel_id,
                    text=clean_text_result,
                    parse_mode=ParseMode.HTML
                )

            state["published_posts"][post_id] = {
                "hash": post["hash"],
                "week": current_week,
                "published_at": now.isoformat(),
                "target_message_id": msg.message_id
            }
            state["history"].append({
                "post_id": post_id,
                "day": today,
                "week": current_week,
                "time": post["time"],
                "published_at": now.isoformat()
            })

            published_count += 1
            print(f"Published post {post_id} for {today} at {post['time']}")

        except Exception as e:
            print(f"Error publishing post {post_id}: {e}")

    if published_count == 0:
        print(f"No new posts to publish for {today}")

    with open("posts.json", "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)

if __name__ == "__main__":
    import asyncio
    asyncio.run(main())