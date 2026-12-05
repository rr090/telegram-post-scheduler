async def main():
    # ... (проверка переменных окружения и загрузка config/state — без изменений)

    bot = Bot(token=bot_token)
    
    now = datetime.utcnow() + timedelta(hours=3)
    today = now.strftime("%A").lower()
    current_week = now.isocalendar()[1]

    print(f"Today is {today}, week {current_week}, time: {now.strftime('%H:%M')}")

    day_tags = config["days_mapping"].get(today, [])
    
    # 1. Управляем offset: берём последний обработанный update_id из state
    last_update_id = state.get("last_update_id", 0)
    offset = last_update_id + 1 if last_update_id else None

    # 2. Явно запрашиваем только посты канала и их редактирования
    updates = await bot.get_updates(
        offset=offset,
        timeout=30,
        allowed_updates=["channel_post", "edited_channel_post"]
    )
    
    today_posts = []
    max_update_id = last_update_id  # чтобы сохранить прогресс

    for update in updates:
        # 3. Для каналов используем channel_post и edited_channel_post
        msg = update.channel_post or update.edited_channel_post
        if not msg:
            continue
        if msg.chat_id != source_channel_id:
            continue

        # Обновляем максимальный update_id, чтобы подтвердить обработку
        if update.update_id > max_update_id:
            max_update_id = update.update_id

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

    # Сохраняем offset, чтобы в следующий раз не запрашивать эти же обновления
    if max_update_id > last_update_id:
        state["last_update_id"] = max_update_id

    today_posts.sort(key=lambda x: (x["time"], x["order"]))

    published_count = 0
    for post in today_posts:
        post_id = str(post["id"])
        
        if post_id in state["published_posts"]:
            saved = state["published_posts"][post_id]
            # 4. Разрешаем перепубликацию, если хэш изменился (пост отредактирован),
            #    даже если неделя та же. Если хэш тот же — пропускаем.
            if saved.get("hash") == post["hash"]:
                continue

        clean_text_result = clean_text(post["text"], config)
        
        try:
            if post["photo"]:
                sent_msg = await bot.send_photo(
                    chat_id=target_channel_id,
                    photo=post["photo"],
                    caption=clean_text_result,
                    parse_mode=ParseMode.HTML
                )
            else:
                sent_msg = await bot.send_message(
                    chat_id=target_channel_id,
                    text=clean_text_result,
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
            print(f"Published post {post_id} for {today} at {post['time']}")

        except Exception as e:
            print(f"Error publishing post {post_id}: {e}")

    if published_count == 0:
        print(f"No new posts to publish for {today}")

    # Сохраняем state (теперь с last_update_id)
    with open("posts.json", "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)