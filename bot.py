import os
import shutil
import asyncio
import subprocess
import imageio_ffmpeg
from aiohttp import web
from pyrogram import Client, filters
from pyrogram.errors import FloodWait

API_ID = int(os.environ.get("API_ID"))
API_HASH = os.environ.get("API_HASH")
BOT_TOKEN = os.environ.get("BOT_TOKEN")
APP_URL = os.environ.get("APP_URL", "").rstrip("/")
STORAGE_CHANNEL = int(os.environ.get("STORAGE_CHANNEL"))
FFMPEG_PATH = imageio_ffmpeg.get_ffmpeg_exe()

bot = Client("stream_bot", api_id=API_ID, api_hash=API_HASH, bot_token=BOT_TOKEN)
routes = web.RouteTableDef()

async def safe_send_doc(client, chat_id, file_path):
    while True:
        try:
            msg = await client.send_document(chat_id, file_path, disable_notification=True)
            await asyncio.sleep(1.5)
            return msg
        except FloodWait as e:
            await asyncio.sleep(e.value + 2)

@bot.on_message(filters.channel & (filters.video | filters.document))
async def channel_post_handler(client, message):
    if message.chat.id == STORAGE_CHANNEL:
        return

    media = message.video or message.document
    if not media:
        return

    chat_id = message.chat.id
    msg_id = message.id
    status_msg = await message.reply_text("⏳ **جاري تقطيع الحلقة ورفعها للمخزن بأمان...**", quote=True)

    work_dir = f"/tmp/hls_{chat_id}_{msg_id}"
    os.makedirs(work_dir, exist_ok=True)
    input_path = os.path.join(work_dir, "input.mp4")

    try:
        await client.download_media(message, file_name=input_path)

        m3u8_path = os.path.join(work_dir, "index.m3u8")
        seg_pattern = os.path.join(work_dir, "seg_%03d.ts")
        cmd = [
            FFMPEG_PATH, "-i", input_path,
            "-c", "copy",
            "-hls_time", "30",
            "-hls_list_size", "0",
            "-hls_segment_filename", seg_pattern,
            m3u8_path
        ]
        process = await asyncio.create_subprocess_exec(*cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        await process.communicate()

        if os.path.exists(input_path):
            os.remove(input_path)

        with open(m3u8_path, "r") as f:
            lines = f.readlines()

        new_m3u8_lines = []
        for line in lines:
            clean_line = line.strip()
            if clean_line.endswith(".ts"):
                seg_file = os.path.join(work_dir, clean_line)
                sent_seg = await safe_send_doc(client, STORAGE_CHANNEL, seg_file)
                seg_url = f"{APP_URL}/seg/{STORAGE_CHANNEL}/{sent_seg.id}.ts"
                new_m3u8_lines.append(seg_url + "\n")
                os.remove(seg_file)
            else:
                new_m3u8_lines.append(line)

        final_m3u8 = os.path.join(work_dir, "playlist.m3u8")
        with open(final_m3u8, "w") as f:
            f.writelines(new_m3u8_lines)

        sent_m3u8 = await safe_send_doc(client, STORAGE_CHANNEL, final_m3u8)
        hls_link = f"{APP_URL}/hls/{STORAGE_CHANNEL}/{sent_m3u8.id}.m3u8"

        await status_msg.edit_text(
            f"🚀 **رابط البث الفوري السريع (HLS):**\n\n`{hls_link}`"
        )
    except Exception as e:
        await status_msg.edit_text(f"❌ حدث خطأ أثناء المعالجة: {str(e)}")
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)

@routes.get("/")
async def home(request):
    return web.Response(text="HLS Stream Bot with Storage Channel is running!", status=200)

@routes.get(r"/hls/{chat_id:-?\d+}/{msg_id:\d+}.m3u8")
async def m3u8_handler(request):
    chat_id = int(request.match_info["chat_id"])
    msg_id = int(request.match_info["msg_id"])
    try:
        message = await bot.get_messages(chat_id, msg_id)
        file_bytes = await bot.download_media(message, in_memory=True)
        content = bytes(file_bytes.getbuffer()).decode("utf-8")
        return web.Response(
            text=content,
            content_type="application/vnd.apple.mpegurl",
            headers={"Access-Control-Allow-Origin": "*"}
        )
    except Exception as e:
        return web.Response(text=str(e), status=500)

@routes.get(r"/seg/{chat_id:-?\d+}/{msg_id:\d+}.ts")
async def segment_handler(request):
    chat_id = int(request.match_info["chat_id"])
    msg_id = int(request.match_info["msg_id"])
    try:
        message = await bot.get_messages(chat_id, msg_id)
        response = web.StreamResponse(
            status=200,
            headers={
                "Content-Type": "video/mp2t",
                "Access-Control-Allow-Origin": "*",
                "Cache-Control": "public, max-age=31536000"
            }
        )
        await response.prepare(request)
        async for chunk in bot.stream_media(message):
            await response.write(chunk)
        await response.write_eof()
        return response
    except Exception as e:
        return web.Response(text=str(e), status=500)

async def start_services():
    await bot.start()
    app = web.Application()
    app.add_routes(routes)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.environ.get("PORT", 8080))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    await asyncio.Event().wait()

if __name__ == "__main__":
    asyncio.get_event_loop().run_until_complete(start_services())
