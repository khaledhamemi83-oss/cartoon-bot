import os
import re
import asyncio
import aiohttp
from aiohttp import web

loop = asyncio.new_event_loop()
asyncio.set_event_loop(loop)

from pyrogram import Client, filters

API_ID = int(os.environ.get("API_ID"))
API_HASH = os.environ.get("API_HASH")
BOT_TOKEN = os.environ.get("BOT_TOKEN")
APP_URL = os.environ.get("APP_URL").rstrip("/")
PORT = int(os.environ.get("PORT", 8080))

bot = Client("stream_bot", api_id=API_ID, api_hash=API_HASH, bot_token=BOT_TOKEN)

@bot.on_message(filters.video | filters.document)
async def handle_video(client, message):
    media = message.video or message.document
    if not media:
        return
    stream_link = f"{APP_URL}/watch/{message.chat.id}/{message.id}.mp4"
    await message.reply_text(
        f"✅ **رابط البث المباشر:**\n\n`{stream_link}`",
        quote=True
    )

@bot.on_message(filters.private & filters.text)
async def handle_text(client, message):
    if not message.text:
        return

    if message.text.strip() == "/start":
        await message.reply_text(
            "👋 **أهلاً بك!**\n\n"
            "أرسل لي رابط الحلقة واكتب بجانبه الاسم الذي تريده، مثلاً:\n"
            "`https://pixeldrain.com هزيم الرعد الحلقة 4`"
        )
        return

    url_match = re.search(r'(https?://[^\s]+)', message.text)
    if not url_match:
        return

    raw_url = url_match.group(1)
    url = raw_url
    if "pixeldrain.com" in url:
        file_id = url.rstrip("/").split("/")[-1].split("?")[0]
        url = "https://pixeldrain.com" + "/api/file/" + file_id

    # استخراج الاسم الجديد من رسالتك لتعديل اسم الملف وعنوان الفيديو
    custom_name = message.text.replace(raw_url, "").strip()
    if custom_name:
        safe_filename = re.sub(r'[\\/*?:"<>|]', "", custom_name) + ".mp4"
    else:
        safe_filename = "episode.mp4"

    temp_path = f"/tmp/{message.id}_{safe_filename}"

    status_msg = await message.reply_text("⏳ جاري سحب الحلقة إلى السيرفر...", quote=True)

    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url) as resp:
                if resp.status != 200:
                    await status_msg.edit_text(f"❌ فشل التحميل من الرابط (رمز الخطأ: {resp.status})")
                    return

                with open(temp_path, "wb") as f:
                    while True:
                        chunk = await resp.content.read(1024 * 1024)
                        if not chunk:
                            break
                        f.write(chunk)

        await status_msg.edit_text("📤 جاري رفع الحلقة إليك بالاسم الجديد...")

        sent_msg = await client.send_video(
            chat_id=message.chat.id,
            video=temp_path,
            file_name=safe_filename,
            caption=f"🎬 **{custom_name}**" if custom_name else None,
            supports_streaming=True
        )

        stream_link = f"{APP_URL}/watch/{message.chat.id}/{sent_msg.id}.mp4"
        await status_msg.edit_text(
            f"✅ **تم الرفع بنجاح!**\n\n"
            f"🔗 **رابط البث المباشر لتطبيقك:**\n`{stream_link}`"
        )

    except Exception as e:
        await status_msg.edit_text(f"❌ حدث خطأ:\n`{str(e)}`")
    finally:
        if os.path.exists(temp_path):
            os.remove(temp_path)

async def stream_handler(request):
    try:
        chat_id = int(request.match_info["chat_id"])
        msg_id = int(request.match_info["msg_id"])
    except ValueError:
        return web.Response(status=400, text="Invalid ID")

    msg = await bot.get_messages(chat_id, msg_id)
    media = msg.video or msg.document
    if not msg or not media:
        return web.Response(status=404, text="Video not found")

    file_size = media.file_size
    range_header = request.headers.get("Range")
    start, end, status = 0, file_size - 1, 200

    if range_header:
        bytes_range = range_header.replace("bytes=", "").split("-")
        start = int(bytes_range[0]) if bytes_range[0] else 0
        end = int(bytes_range[1]) if len(bytes_range) > 1 and bytes_range[1] else file_size - 1
        status = 206

    chunk_size = 1024 * 1024
    offset = start // chunk_size
    first_chunk_cut = start % chunk_size

    headers = {
        "Content-Type": "video/mp4",
        "Accept-Ranges": "bytes",
        "Content-Length": str(end - start + 1),
        "Content-Range": f"bytes {start}-{end}/{file_size}",
    }

    response = web.StreamResponse(status=status, headers=headers)
    await response.prepare(request)

    bytes_sent = 0
    total_to_send = end - start + 1

    async for chunk in bot.stream_media(msg, offset=offset):
        if first_chunk_cut > 0:
            chunk = chunk[first_chunk_cut:]
            first_chunk_cut = 0
        if bytes_sent + len(chunk) > total_to_send:
            chunk = chunk[:total_to_send - bytes_sent]
        await response.write(chunk)
        bytes_sent += len(chunk)
        if bytes_sent >= total_to_send:
            break

    return response

async def health_check(request):
    return web.Response(text="Bot is running!")

async def main():
    await bot.start()
    app = web.Application()
    app.router.add_get("/", health_check)
    app.router.add_get("/watch/{chat_id}/{msg_id}.mp4", stream_handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    print("Server started successfully!")
    await asyncio.Event().wait()

if __name__ == "__main__":
    loop.run_until_complete(main())
