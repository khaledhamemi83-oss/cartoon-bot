import os
import re
import json
import asyncio
import subprocess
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
CHANNEL_ID = -1005788546296

bot = Client("stream_bot", api_id=API_ID, api_hash=API_HASH, bot_token=BOT_TOKEN)

def get_video_info(video_path, thumb_path):
    duration, width, height = 1440, 1280, 720
    has_thumb = False
    try:
        cmd = [
            "ffprobe", "-v", "quiet", "-print_format", "json",
            "-show_format", "-show_streams", video_path
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        data = json.loads(result.stdout)
        if "format" in data and "duration" in data["format"]:
            duration = int(float(data["format"]["duration"]))
        for stream in data.get("streams", []):
            if stream.get("codec_type") == "video":
                width = int(stream.get("width", 1280))
                height = int(stream.get("height", 720))
                break

        subprocess.run(
            ["ffmpeg", "-y", "-i", video_path, "-ss", "00:01:00", "-vframes", "1", "-q:v", "2", thumb_path],
            capture_output=True, timeout=15
        )
        if os.path.exists(thumb_path):
            has_thumb = True
    except Exception:
        pass
    return duration, width, height, (thumb_path if has_thumb else None)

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
        await message.reply_text("👋 أهلاً بك! أرسل لي رابط الحلقة واسمها لنشرها فوراً.")
        return

    url_match = re.search(r'(https?://[^\s]+)', message.text)
    if not url_match:
        return

    raw_url = url_match.group(1)
    url = raw_url
    if "pixeldrain.com" in url:
        file_id = url.rstrip("/").split("/")[-1].split("?")[0]
        url = "https://pixeldrain.com" + "/api/file/" + file_id

    custom_name = message.text.replace(raw_url, "").strip()
    safe_filename = (re.sub(r'[\\/*?:"<>|]', "", custom_name) + ".mp4") if custom_name else "episode.mp4"
    temp_path = f"/tmp/{message.id}_{safe_filename}"
    thumb_path = f"/tmp/{message.id}_thumb.jpg"

    status_msg = await message.reply_text("⏳ جاري سحب الحلقة إلى السيرفر...", quote=True)

    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url) as resp:
                if resp.status != 200:
                    await status_msg.edit_text(f"❌ فشل التحميل (رمز الخطأ: {resp.status})")
                    return

                with open(temp_path, "wb") as f:
                    while True:
                        chunk = await resp.content.read(1024 * 1024)
                        if not chunk:
                            break
                        f.write(chunk)

        await status_msg.edit_text("📤 جاري تجهيز الصورة المصغرة ورفع الحلقة...")

        duration, width, height, thumb = await asyncio.to_thread(get_video_info, temp_path, thumb_path)

        try:
            target_chat = CHANNEL_ID
            sent_msg = await client.send_video(
                chat_id=target_chat,
                video=temp_path,
                file_name=safe_filename,
                caption=custom_name if custom_name else None,
                duration=duration,
                width=width,
                height=height,
                thumb=thumb,
                supports_streaming=True
            )
        except Exception:
            target_chat = message.chat.id
            sent_msg = await client.send_video(
                chat_id=target_chat,
                video=temp_path,
                file_name=safe_filename,
                caption=custom_name if custom_name else None,
                duration=duration,
                width=width,
                height=height,
                thumb=thumb,
                supports_streaming=True
            )

        stream_link = f"{APP_URL}/watch/{target_chat}/{sent_msg.id}.mp4"
        await status_msg.edit_text(
            f"✅ **تم الرفع بنجاح!**\n\n"
            f"🎬 **{custom_name if custom_name else 'الحلقة'}**\n"
            f"🔗 **رابط البث المباشر لتطبيقك:**\n`{stream_link}`"
        )

    except Exception as e:
        await status_msg.edit_text(f"❌ حدث خطأ:\n`{str(e)}`")
    finally:
        if os.path.exists(temp_path):
            os.remove(temp_path)
        if os.path.exists(thumb_path):
            os.remove(thumb_path)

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
