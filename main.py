import os
import json
import re
import hashlib
import html
from datetime import datetime, timedelta, timezone
from telegram import Bot
from telegram.constants import ParseMode

STATE_FILE = "posts.json"

def load_state():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            print("Warning: failed to load state: " + str(e))
    return {"published_posts": {}, "history": []}

def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)

def parse_int_env(name):
    raw = os.environ.get(name)
    if raw is None:
        print("Environment variable " + name + " is not set")
        return None
    raw = raw.strip()
    if not raw:
        print("Environment variable " + name + " is empty")
        return None
    try:
        return int(raw)
    except ValueError:
        print("Environment variable " + name + " has invalid value: " + repr(raw))
        return None

def extract_time(text):
    match = re.search(r"#(\d{1,2}:\d{2})", text)
    if match:
        return match.group(1)
    return None

def extract_order(text, order_mapping):
    lower = text.lower()
    for order_num, tags in order_mapping.items():
        for tag in tags:
            if tag.lower() in lower:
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
    clean = re.sub(r"[ \t]+", " ", clean)
    clean = re.sub(r"\n\s*\n", "\n\n", clean)
    return clean.strip()

def get_text_hash(text):
    return hashlib.md5(text.encode("utf-8")).hexdigest()

def get_day_key(now):
    names = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
    return names[now.weekday()]

async def main():
    state = load_state()
    save_state(state)

    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN")
    source_channel_id = parse_int_env("SOURCE_CHANNEL_ID")
    target_channel_id = parse_int_env("TARGET_CHANNEL_ID")

    print("Diagnostics: token set = " + str(bool(bot_token)))
    print("Diagnostics: source = " + str(source_channel_id))
    print("Diagnostics: target = " + str(target_channel_id))

    if not bot_token or source_channel_id is None or target_channel_id is None:
        print("Ошибка: не найдены необходимые переменные окружения")
        save_state(state)
        return

    if not os.path.exists("config.json"):
        print("Ошибка: config.json не найден")
        save_state(state)
        return

    with open("config.json", "r", encoding="utf-8") as f:
        config = json.load(f)

    bot = Bot(token=bot_token)

    now = datetime.now(timezone.utc).astimezone(timezone(timedelta(hours=3)))
    today = get_day_key(now)
    current_week = now.isocalendar()[1]

    print("Today is " + today + ", week " + str(current_week) + ", time: " + now.strftime("%H:%M"))

    day_tags = config["days_mapping"].get(today, [])
    print("Day tags: " + str(day_tags))

    last_update_id = state.get("last_update_id", 0)
    offset = last_update_id + 1 if last_update_id else None
    print("Using offset: " + str(offset))

    try:
        updates = await bot.get_updates(
            offset=offset,
            timeout=30,
            allowed_updates=["channel_post", "edited_channel_post"]
        )
    except Exception as e:
        print("Error calling get_updates: " + str(e))
        save_state(state)
        return

    print("Received updates: " + str(len(updates)))

    today_posts = []
    max_update_id = last_update_id

    for update in updates:
        if update.update_id > max_update_id:
            max_update_id = update.update_id

        msg = update.channel_post or update.edited_channel_post
        if not msg:
            print("Update " + str(update.update_id) + ": not a channel post, skipping")
            continue

        msg_text = msg.text or msg.caption or ""
        preview = msg_text[:60].replace("\n", " ")
        print("Update " + str(update.update_id) + ": chat_id=" + str(msg.chat_id) + ", text=" + repr(preview))

        if msg.chat_id != source_channel_id:
            print("  -> chat_id mismatch, skipping")
            continue

        has_day_tag = any(tag.lower() in msg_text.lower() for tag in day_tags)
        if not has_day_tag:
            print("  -> no day tag, skipping")
            continue

        post_time = extract_time(msg_text)
        if not post_time:
            print("  -> no time found, skipping")
            continue

        order = extract_order(msg_text, config["order_mapping"])
        text_hash = get_text_hash(msg_text)

        photo_id = None
        if msg.photo:
            photo_id = msg.photo[-1].file_id

        today_posts.append({
            "id": msg.message_id,
            "text": msg_text,
            "time": post_time,
            "order": order,
            "hash": text_hash,
            "photo": photo_id
        })

    if max_update_id > last_update_id:
        state["last_update_id"] = max_update_id
        print("Updated last_update_id to " + str(max_update_id))

    today_posts.sort(key=lambda x: (x["time"], x["order"]))
    print("Matching posts for today: " + str(len(today_posts)))

    published_count = 0
    for post in today_posts:
        post_id = str(post["id"])

        if post_id in state["published_posts"]:
            saved = state["published_posts"][post_id]
            if saved.get("hash") == post["hash"]:
                print("Post " + post_id + ": already published with same hash, skipping")
                continue

        clean_result = clean_text(post["text"], config)
        safe_text = html.escape(clean_result)

        try:
            if post["photo"]:
                caption = safe_text
                if len(caption) > 1024:
                    caption = caption[:1021] + "..."
                sent_msg = await bot.send_photo(
                    chat_id=target_channel_id,
                    photo=post["photo"],
                    caption=caption,
                    parse_mode=ParseMode.HTML
                )
            else:
                sent_msg = await bot.send_message(
                    chat_id=target_channel_id,
                    text=safe_text,
                    parse_mode=ParseMode.HTML
                )

            state["published_posts"][post_id] = {
                "hash": post["hash"],
                "week": current_week,
                "published_at": now.isoformat(),
                "target_message_id": sent_msg.message_id
            }
            state["history"].append({
                "post_id": post_id,
                "day": today,
                "week": current_week,
                "time": post["time"],
                "published_at": now.isoformat()
            })

            published_count += 1
            print("Published post " + post_id + " for " + today + " at " + post["time"])

        except Exception as e:
            print("Error publishing post " + post_id + ": " + str(e))

    if published_count == 0:
        print("No new posts to publish for " + today)
    else:
        print("Published total: " + str(published_count))

    save_state(state)
    print("State saved to posts.json")

if __name__ == "__main__":
    import asyncio
    asyncio.run(main())