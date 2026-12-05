import os
import json
import re
import hashlib
import html
from datetime import datetime, timedelta, timezone
from telegram import Bot
from telegram.constants import ParseMode

try:
    from zoneinfo import ZoneInfo
    HAS_ZONEINFO = True
except ImportError:
    HAS_ZONEINFO = False

STATE_FILE = "posts.json"
DEFAULT_TZ_OFFSET = 3

def load_state():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                state = json.load(f)
        except Exception as e:
            print("Warning: failed to load state: " + str(e))
            state = {}
    else:
        state = {}
    state.setdefault("published_posts", {})
    state.setdefault("pending_posts", {})
    state.setdefault("history", [])
    return state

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
    match = re.search(r"#(\d{1,2}):(\d{2})", text)
    if not match:
        return None
    hh = int(match.group(1))
    mm = int(match.group(2))
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        return None
    return "%02d:%02d" % (hh, mm)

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

def get_now(config):
    tz_name = config.get("timezone")
    if HAS_ZONEINFO and tz_name:
        try:
            return datetime.now(ZoneInfo(tz_name))
        except Exception as e:
            print("Warning: timezone " + str(tz_name) + " failed: " + str(e))
    return datetime.now(timezone.utc).astimezone(timezone(timedelta(hours=DEFAULT_TZ_OFFSET)))

def get_day_key(now):
    names = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
    return names[now.weekday()]

def build_scheduled_at(post_time, now):
    hh, mm = map(int, post_time.split(":"))
    return now.replace(hour=hh, minute=mm, second=0, microsecond=0)

async def send_post(bot, target_channel_id, post, config):
    clean_result = clean_text(post["text"], config)
    safe_text = html.escape(clean_result)
    if post.get("photo"):
        caption = safe_text
        if len(caption) > 1024:
            caption = caption[:1021] + "..."
        return await bot.send_photo(
            chat_id=target_channel_id,
            photo=post["photo"],
            caption=caption,
            parse_mode=ParseMode.HTML
        )
    return await bot.send_message(
        chat_id=target_channel_id,
        text=safe_text,
        parse_mode=ParseMode.HTML
    )

async def try_edit_target(bot, target_channel_id, target_msg_id, post, config):
    safe_text = html.escape(clean_text(post["text"], config))
    if post.get("photo"):
        caption = safe_text
        if len(caption) > 1024:
            caption = caption[:1021] + "..."
        await bot.edit_message_caption(
            chat_id=target_channel_id,
            message_id=target_msg_id,
            caption=caption,
            parse_mode=ParseMode.HTML
        )
    else:
        await bot.edit_message_text(
            chat_id=target_channel_id,
            message_id=target_msg_id,
            text=safe_text,
            parse_mode=ParseMode.HTML
        )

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
    now = get_now(config)
    today = get_day_key(now)
    current_week = now.isocalendar()[1]

    print("Now: " + now.isoformat() + ", day=" + today + ", week=" + str(current_week))

    day_tags = config["days_mapping"].get(today, [])
    print("Day tags for today: " + str(day_tags))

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
    max_update_id = last_update_id

    for update in updates:
        if update.update_id > max_update_id:
            max_update_id = update.update_id

        msg = update.channel_post or update.edited_channel_post
        if not msg:
            continue

        msg_text = msg.text or msg.caption or ""
        preview = msg_text[:60].replace("\n", " ")
        print("Update " + str(update.update_id) + ": chat_id=" + str(msg.chat_id) + ", text=" + repr(preview))

        if msg.chat_id != source_channel_id:
            print("  -> chat_id mismatch, skip")
            continue

        try:
            if now - msg.date > timedelta(hours=24):
                print("  -> message older than 24h, skip")
                continue
        except Exception:
            pass

        if not day_tags:
            continue

        has_day_tag = any(tag.lower() in msg_text.lower() for tag in day_tags)
        if not has_day_tag:
            print("  -> no day tag for today, skip")
            continue

        post_time = extract_time(msg_text)
        if not post_time:
            print("  -> no time, skip")
            continue

        order = extract_order(msg_text, config["order_mapping"])
        text_hash = get_text_hash(msg_text)
        photo_id = msg.photo[-1].file_id if msg.photo else None
        post_id = str(msg.message_id)

        post = {
            "id": post_id,
            "text": msg_text,
            "time": post_time,
            "order": order,
            "hash": text_hash,
            "photo": photo_id,
            "day": today,
            "week": current_week,
            "scheduled_at": build_scheduled_at(post_time, now).isoformat()
        }

        if post_id in state["published_posts"]:
            saved = state["published_posts"][post_id]
            if saved.get("hash") == text_hash:
                print("  -> already published with same hash, skip")
                continue
            print("  -> edited after publish")
            target_msg_id = saved.get("target_message_id")
            if target_msg_id:
                try:
                    await try_edit_target(bot, target_channel_id, target_msg_id, post, config)
                    saved["hash"] = text_hash
                    print("  -> target message edited")
                    continue
                except Exception as e:
                    print("  -> edit failed, will re-publish: " + str(e))
                    post["scheduled_at"] = now.isoformat()
                    state["pending_posts"][post_id] = post
                    continue
            else:
                post["scheduled_at"] = now.isoformat()
                state["pending_posts"][post_id] = post
                print("  -> no target msg id, re-queue for immediate publish")
                continue

        if post_id in state["pending_posts"]:
            existing = state["pending_posts"][post_id]
            if existing.get("hash") == text_hash:
                print("  -> already pending with same hash, skip")
                continue
            print("  -> pending post updated")
            existing["text"] = msg_text
            existing["hash"] = text_hash
            existing["photo"] = photo_id
            continue

        print("  -> added to pending, scheduled_at=" + post["scheduled_at"])
        state["pending_posts"][post_id] = post

    if max_update_id > last_update_id:
        state["last_update_id"] = max_update_id
        print("Updated last_update_id to " + str(max_update_id))

    due = []
    for post_id, post in list(state["pending_posts"].items()):
        sched_str = post.get("scheduled_at")
        if not sched_str:
            due.append((post_id, post))
            continue
        try:
            sched = datetime.fromisoformat(sched_str)
            if sched.tzinfo is None:
                sched = sched.replace(tzinfo=now.tzinfo)
        except Exception as e:
            print("Warning: bad scheduled_at for " + post_id + ": " + str(e))
            due.append((post_id, post))
            continue
        if sched <= now:
            due.append((post_id, post))

    due.sort(key=lambda x: (x[1].get("time", ""), x[1].get("order", 1)))
    print("Due to publish now: " + str(len(due)))

    published_count = 0
    for post_id, post in due:
        try:
            sent_msg = await send_post(bot, target_channel_id, post, config)
            state["published_posts"][post_id] = {
                "hash": post["hash"],
                "week": post.get("week", current_week),
                "published_at": now.isoformat(),
                "target_message_id": sent_msg.message_id
            }
            state["history"].append({
                "post_id": post_id,
                "day": post.get("day", today),
                "week": post.get("week", current_week),
                "time": post.get("time"),
                "published_at": now.isoformat()
            })
            if post_id in state["pending_posts"]:
                del state["pending_posts"][post_id]
            published_count += 1
            print("Published post " + post_id + " scheduled " + str(post.get("time")))
        except Exception as e:
            print("Error publishing post " + post_id + ": " + str(e))

    if published_count == 0:
        print("No posts due right now")
    else:
        print("Published this run: " + str(published_count))

    save_state(state)
    print("State saved. Pending=" + str(len(state["pending_posts"])) + ", Published=" + str(len(state["published_posts"])))

if __name__ == "__main__":
    import asyncio
    asyncio.run(main())