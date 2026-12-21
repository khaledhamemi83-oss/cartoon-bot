import os
import re
import gc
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

def process_and_compress_video(raw_path, out_path, thumb_path):
    duration, width, height = 1440, 854, 480
    has_thumb = False
    try:
        cmd_compress = [
            "ffmpeg", "-y", "-i", raw_path,
            "-vf", "scale=-2:480",
            "-c:v", "libx264", "-crf", "28", "-preset", "ultrafast",
            "-c:a", "aac", "-b:a", "96k",
            "-movflags", "+faststart",
            out_path
        ]
        subprocess.run(cmd_compress, capture_output=True, timeout=480)
        target = out_path if (os.path.exists(out_path) and os.path.getsize(out_path) > 10000) else raw_path

        cmd_probe = ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", target]
        result = subprocess.run(cmd_probe, capture_output=True, text=True, timeout=15)
        data = json.loads(result.stdout)
        if "format" in data and "duration" in data["format"]:
            duration = int(float(data["format"]["duration"]))
        for stream in data.get("streams", []):
            if stream.get("codec_type") == "video":
                width = int(stream.get("width", 854))
                height = int(stream.get("height", 480))
                break

        subprocess.run(["ffmpeg", "-y", "-i", target, "-ss", "00:01:00", "-vframes", "1", "-q:v", "2", thumb_path], capture_output=True, timeout=15)
        if os.path.exists(thumb_path):
            has_thumb = True
        return target, duration, width, height, (thumb_path if has_thumb else None)
    except Exception:
        return raw_path, duration, width, height, None
async def upload_single_episode(client, session, url, ep_title, msg_id_prefix, status_msg=None):
    safe_filename = re.sub(r'[\\/*?:"<>|]', "", ep_title) + ".mp4"
    raw_path = f"/tmp/raw_{msg_id_prefix}_{safe_filename}"
    out_path = f"/tmp/opt_{msg_id_prefix}_{safe_filename}"
    thumb_path = f"/tmp/{msg_id_prefix}_thumb.jpg"

    try:
        headers = {"User-Agent": "Mozilla/5.0"}
        timeout = aiohttp.ClientTimeout(total=600, sock_connect=30, sock_read=60)
        async with session.get(url, headers=headers, timeout=timeout) as resp:
            if resp.status != 200:
                return f"HTTP {resp.status}"
            with open(raw_path, "wb") as f:
                while True:
                    chunk = await resp.content.read(1024 * 1024)
                    if not chunk:
                        break
                    f.write(chunk)

        if status_msg:
            try:
                await status_msg.edit_text(f"⚙️ جاري ضغط وتسريع **{ep_title}** لتعمل بسرعة على أي إنترنت...")
            except Exception:
                pass

        final_path, duration, width, height, thumb = await asyncio.to_thread(
            process_and_compress_video, raw_path, out_path, thumb_path
        )

        if status_msg:
            try:
                await status_msg.edit_text(f"⬆️ جاري رفع **{ep_title}** إلى القناة...")
            except Exception:
                pass

        sent_msg = await asyncio.wait_for(
            client.send_video(
                chat_id=CHANNEL_ID,
                video=final_path,
                file_name=safe_filename,
                caption=ep_title,
                duration=duration,
                width=width,
                height=height,
                thumb=thumb,
                supports_streaming=True
            ),
            timeout=600
        )

        stream_link = f"{APP_URL}/watch/{CHANNEL_ID}/{sent_msg.id}.mp4"
        await sent_msg.reply_text(f"✅ **رابط البث المباشر:**\n\n`{stream_link}`", quote=True)
        return "OK"
    except asyncio.TimeoutError:
        return "انتهت مهلة التحميل أو الضغط (Timeout)"
    except Exception as e:
        return str(e)
    finally:
        for p in [raw_path, out_path, thumb_path]:
            if os.path.exists(p):
                os.remove(p)
        gc.collect()

@bot.on_message(filters.chat(CHANNEL_ID))
async def cache_channel(client, message):
    pass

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
    rest_text = message.text.replace(raw_url, "").strip()

    start_ep, end_ep = 1, 5
    range_match = re.search(r'(\d+)\s*[-:]\s*(\d+)', rest_text)
    if range_match:
        start_ep = int(range_match.group(1))
        end_ep = int(range_match.group(2))
        custom_name = rest_text.replace(range_match.group(0), "").strip()
    else:
        custom_name = rest_text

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
            try:
                async with session.get(meta_url, timeout=30) as resp:
                    if resp.status != 200:
                        await status_msg.edit_text("❌ فشل الوصول إلى بيانات الموسم.")
                        return
                    meta = await resp.json()
            except Exception as e:
                await status_msg.edit_text(f"❌ خطأ في الاتصال بالموقع:\n`{e}`")
                return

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
            total = len(mp4_files)
            start_idx = max(1, start_ep)
            end_idx = min(total, end_ep)

            if start_idx > total:
                await status_msg.edit_text(f"❌ رقم البداية ({start_idx}) أكبر من عدد الحلقات المتوفرة ({total}).")
                return

            show_title = custom_name if custom_name else item_id
            batch_count = end_idx - start_idx + 1
            await status_msg.edit_text(
                f"🎬 تم العثور على **{total}** حلقة.\n"
                f"📦 سيتم الآن سحب وضغط ورفع **{batch_count}** حلقات (من **{start_idx}** إلى **{end_idx}**)..."
            )

            success_count = 0
            failed_eps = []

            for idx in range(start_idx, end_idx + 1):
                fname = mp4_files[idx - 1]
                encoded_fname = quote(fname)
                ep_url = f"https://{ARCHIVE_HOST}/download/{item_id}/{encoded_fname}"
                ep_caption = f"{show_title} - الحلقة {idx}"

                await status_msg.edit_text(f"⏳ جاري تحميل **{ep_caption}** ({idx} من {end_idx})...")
                res = await upload_single_episode(client, session, ep_url, ep_caption, f"{message.id}_{idx}", status_msg)

                if res == "OK":
                    success_count += 1
                else:
                    failed_eps.append(f"الحلقة {idx}: {res}")

                await asyncio.sleep(3)

            summary = f"🎉 انتهت الدفعة! تم رفع **{success_count}** من أصل **{batch_count}** حلقات (من {start_idx} إلى {end_idx})."
            if failed_eps:
                summary += "\n\n⚠️ حلقات تعذر رفعها:\n" + "\n".join(failed_eps)
            if end_idx < total:
                next_start = end_idx + 1
                next_end = min(total, end_idx + 5)
                summary += f"\n\n👉 لاستكمال الـ 5 حلقات التالية، أرسل:\n`{raw_url} {show_title} {next_start}-{next_end}`"

            await status_msg.edit_text(summary)
        return

    url = raw_url
    if PIXELDRAIN_HOST in url:
        file_id = url.rstrip("/").split("/")[-1].split("?")[0]
        url = f"https://{PIXELDRAIN_HOST}/api/file/{file_id}"

    ep_title = custom_name if custom_name else "episode"
    status_msg = await message.reply_text("⏳ جاري سحب الحلقة...", quote=True)

    async with aiohttp.ClientSession() as session:
        res = await upload_single_episode(client, session, url, ep_title, str(message.id), status_msg)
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

    try:
        msg = await bot.get_messages(chat_id, msg_id)
        media = msg.video or msg.document
        if not msg or not media:
            return web.Response(status=404, text="Video not found")
    except Exception as e:
        return web.Response(status=500, text=str(e))

    file_size = media.file_size
    range_header = request.headers.get("Range")
    start, end, status = 0, file_size - 1, 200

    headers = {
        "Content-Type": "video/mp4",
        "Accept-Ranges": "bytes",
        "Access-Control-Allow-Origin": "*",
        "Cache-Control": "no-cache",
    }

    if range_header:
        bytes_range = range_header.replace("bytes=", "").split("-")
        start = int(bytes_range[0]) if bytes_range[0] else 0
        end = int(bytes_range[1]) if len(bytes_range) > 1 and bytes_range[1] else file_size - 1
        if end >= file_size:
            end = file_size - 1
        status = 206
        headers["Content-Range"] = f"bytes {start}-{end}/{file_size}"

    total_to_send = end - start + 1
    headers["Content-Length"] = str(total_to_send)

    chunk_size = 1024 * 1024
    offset = start // chunk_size
    first_chunk_cut = start % chunk_size

    response = web.StreamResponse(status=status, headers=headers)
    await response.prepare(request)

    bytes_sent = 0

    try:
        async for chunk in bot.stream_media(msg, offset=offset):
            if first_chunk_cut > 0:
                if len(chunk) <= first_chunk_cut:
                    first_chunk_cut -= len(chunk)
                    continue
                chunk = chunk[first_chunk_cut:]
                first_chunk_cut = 0

            remaining = total_to_send - bytes_sent
            if len(chunk) > remaining:
                chunk = chunk[:remaining]

            await response.write(chunk)
            bytes_sent += len(chunk)
            if bytes_sent >= total_to_send:
                break
    except Exception:
        pass

    return response

async def health_check(request):
    return web.Response(text="Bot is running!")

async def keep_alive():
    while True:
        await asyncio.sleep(300)
        try:
            async with aiohttp.ClientSession() as session:
                await session.get(APP_URL, timeout=10)
        except Exception:
            pass

async def main():
    await bot.start()
    try:
        m = await bot.send_message(CHANNEL_ID, ".")
        await m.delete()
    except Exception as e:
        print("Channel init:", e)
    asyncio.create_task(keep_alive())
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
