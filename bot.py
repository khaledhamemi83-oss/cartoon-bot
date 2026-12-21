import os
import re
import json
import asyncio
import subprocess
import aiohttp
from aiohttp import web
from urllib.parse import quote

loop = asyncio.new_event_loop()
asyncio.set_event_loop(loop)

from pyrogram import Client, filters

API_ID = int(os.environ.get("API_ID"))
API_HASH = os.environ.get("API_HASH")
BOT_TOKEN = os.environ.get("BOT_TOKEN")
APP_URL = os.environ.get("APP_URL").rstrip("/")
PORT = int(os.environ.get("PORT", 8080))
CHANNEL_ID = -1005788546296

ARCHIVE_HOST = ".".join(["archive", "org"])
PIXELDRAIN_HOST = ".".join(["pixeldrain", "com"])

bot = Client("stream_bot", api_id=API_ID, api_hash=API_HASH, bot_token=BOT_TOKEN)

def get_video_info(video_path, thumb_path):
    duration, width, height = 1440, 1280, 720
    has_thumb = False
    try:
        cmd = ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", video_path]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        data = json.loads(result.stdout)
        if "format" in data and "duration" in data["format"]:
            duration = int(float(data["format"]["duration"]))
        for stream in data.get("streams", []):
            if stream.get("codec_type") == "video":
                width = int(stream.get("width", 1280))
                height = int(stream.get("height", 720))
                break
        subprocess.run(["ffmpeg", "-y", "-i", video_path, "-ss", "00:01:00", "-vframes", "1", "-q:v", "2", thumb_path], capture_output=True, timeout=15)
        if os.path.exists(thumb_path):
            has_thumb = True
    except Exception:
        pass
    return duration, width, height, (thumb_path if has_thumb else None)

async def upload_single_episode(client, session, url, ep_title, msg_id_prefix):
    safe_filename = re.sub(r'[\\/*?:"<>|]', "", ep_title) + ".mp4"
    temp_path = f"/tmp/{msg_id_prefix}_{safe_filename}"
    thumb_path = f"/tmp/{msg_id_prefix}_thumb.jpg"

    try:
        headers = {"User-Agent": "Mozilla/5.0"}
        async with session.get(url, headers=headers) as resp:
            if resp.status != 200:
                return f"HTTP {resp.status}"
            with open(temp_path, "wb") as f:
                while True:
                    chunk = await resp.content.read(1024 * 1024)
                    if not chunk:
                        break
                    f.write(chunk)

        duration, width, height, thumb = await asyncio.to_thread(get_video_info, temp_path, thumb_path)

        sent_msg = await client.send_video(
            chat_id=CHANNEL_ID,
            video=temp_path,
            file_name=safe_filename,
            caption=ep_title,
            duration=duration,
            width=width,
            height=height,
            thumb=thumb,
            supports_streaming=True
        )

        stream_link = f"{APP_URL}/watch/{CHANNEL_ID}/{sent_msg.id}.mp4"
        await sent_msg.reply_text(f"✅ **رابط البث المباشر:**\n\n`{stream_link}`", quote=True)
        return "OK"
    except Exception as e:
        return str(e)
    finally:
        if os.path.exists(temp_path):
            os.remove(temp_path)
        if os.path.exists(thumb_path):
            os.remove(thumb_path)
@bot.on_message(filters.video | filters.document)
async def handle_video(client, message):
    media = message.video or message.document
    if not media:
        return
    stream_link = f"{APP_URL}/watch/{message.chat.id}/{message.id}.mp4"
    await message.reply_text(f"✅ **رابط البث المباشر:**\n\n`{stream_link}`", quote=True)

@bot.on_message(filters.private & filters.text)
async def handle_text(client, message):
    if not message.text:
        return

    url_match = re.search(r'(https?://[^\s]+)', message.text)
    if not url_match:
        return

    raw_url = url_match.group(1)
    custom_name = message.text.replace(raw_url, "").strip()

    if ARCHIVE_HOST in raw_url and not raw_url.lower().endswith(".mp4"):
        parts = [p for p in raw_url.split("/") if p]
        item_id = None
        for key in ["details", "download"]:
            if key in parts and parts.index(key) + 1 < len(parts):
                item_id = parts[parts.index(key) + 1]
                break

        if not item_id:
            await message.reply_text("❌ تعذر استخراج معرف الموسم.", quote=True)
            return

        status_msg = await message.reply_text("🔍 جاري فحص الموسم واستخراج قائمة الحلقات...", quote=True)
        meta_url = f"https://{ARCHIVE_HOST}/metadata/{item_id}"

        async with aiohttp.ClientSession() as session:
            async with session.get(meta_url) as resp:
                if resp.status != 200:
                    await status_msg.edit_text("❌ فشل الوصول إلى بيانات الموسم.")
                    return
                meta = await resp.json()

            files = meta.get("files", [])
            mp4_files = [
                f["name"] for f in files
                if f.get("name", "").lower().endswith(".mp4") and f.get("source") == "original"
            ]
            if not mp4_files:
                mp4_files = [f["name"] for f in files if f.get("name", "").lower().endswith(".mp4")]
            mp4_files.sort()

            if not mp4_files:
                await status_msg.edit_text("❌ لم يتم العثور على ملفات MP4 في هذا الرابط.")
                return

            show_title = custom_name if custom_name else item_id
            total = len(mp4_files)
            await status_msg.edit_text(f"🎬 تم العثور على **{total}** حلقة! سيبدأ السحب والنشر التلقائي الآن...")

            success_count = 0
            last_error = ""
            for idx, fname in enumerate(mp4_files, start=1):
                encoded_fname = quote(fname)
                ep_url = f"https://{ARCHIVE_HOST}/download/{item_id}/{encoded_fname}"
                ep_caption = f"{show_title} - الحلقة {idx}"
                await status_msg.edit_text(f"⏳ جاري سحب ورفع **{ep_caption}** ({idx} من {total})...")
                res = await upload_single_episode(client, session, ep_url, ep_caption, f"{message.id}_{idx}")
                if res == "OK":
                    success_count += 1
                else:
                    last_error = res
                await asyncio.sleep(2)

            if success_count == 0 and last_error:
                await status_msg.edit_text(f"❌ فشل رفع الحلقات. السبب:\n`{last_error}`")
            else:
                await status_msg.edit_text(f"🎉 اكتمل رفع الموسم بنجاح! تم نشر **{success_count}** من أصل **{total}** حلقة في القناة.")
        return

    url = raw_url
    if PIXELDRAIN_HOST in url:
        file_id = url.rstrip("/").split("/")[-1].split("?")[0]
        url = f"https://{PIXELDRAIN_HOST}/api/file/{file_id}"

    ep_title = custom_name if custom_name else "episode"
    status_msg = await message.reply_text("⏳ جاري سحب الحلقة...", quote=True)

    async with aiohttp.ClientSession() as session:
        res = await upload_single_episode(client, session, url, ep_title, str(message.id))
        if res == "OK":
            await status_msg.delete()
        else:
            await status_msg.edit_text(f"❌ فشل تحميل أو رفع الحلقة:\n`{res}`")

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
