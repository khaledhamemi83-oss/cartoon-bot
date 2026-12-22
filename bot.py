import os
import re
import math
import asyncio
from aiohttp import web
from pyrogram import Client, filters

API_ID = int(os.environ.get("API_ID"))
API_HASH = os.environ.get("API_HASH")
BOT_TOKEN = os.environ.get("BOT_TOKEN")
APP_URL = os.environ.get("APP_URL", "").rstrip("/")

bot = Client("stream_bot", api_id=API_ID, api_hash=API_HASH, bot_token=BOT_TOKEN)
routes = web.RouteTableDef()

@bot.on_message(filters.channel & (filters.video | filters.document))
async def channel_post_handler(client, message):
    media = message.video or message.document
    if not media:
        return
    chat_id = message.chat.id
    msg_id = message.id
    stream_link = f"{APP_URL}/watch/{chat_id}/{msg_id}.mp4"
    await message.reply_text(
        f"✅ **رابط البث المباشر:**\n\n`{stream_link}`",
        quote=True
    )

@routes.get("/")
async def home(request):
    return web.Response(text="Bot is running!", status=200)

@routes.get(r"/watch/{chat_id:-?\d+}/{msg_id:\d+}.mp4")
async def stream_handler(request):
    chat_id = int(request.match_info["chat_id"])
    msg_id = int(request.match_info["msg_id"])

    try:
        message = await bot.get_messages(chat_id, msg_id)
        media = message.video or message.document
        if not media:
            return web.Response(text="Media not found", status=404)

        file_size = media.file_size
        mime_type = getattr(media, "mime_type", None) or "video/mp4"
        if not mime_type.startswith("video/"):
            mime_type = "video/mp4"

        range_header = request.headers.get("Range")
        start = 0
        end = file_size - 1

        if range_header:
            match = re.match(r"bytes=(\d+)-(\d*)", range_header)
            if match:
                start = int(match.group(1))
                if match.group(2):
                    end = int(match.group(2))

        if start >= file_size:
            return web.Response(status=416)

        content_length = end - start + 1
        chunk_size = 1024 * 1024  # 1MB
        offset_chunks = start // chunk_size
        skip_bytes = start % chunk_size

        headers = {
            "Content-Type": mime_type,
            "Accept-Ranges": "bytes",
            "Content-Length": str(content_length),
            "Access-Control-Allow-Origin": "*",
            "Content-Disposition": "inline",
        }

        if range_header:
            headers["Content-Range"] = f"bytes {start}-{end}/{file_size}"
            status = 206
        else:
            status = 200

        response = web.StreamResponse(status=status, headers=headers)
        await response.prepare(request)

        bytes_sent = 0
        first_chunk = True

        async for chunk in bot.stream_media(message, offset=offset_chunks):
            if first_chunk and skip_bytes > 0:
                chunk = chunk[skip_bytes:]
                first_chunk = False
            else:
                first_chunk = False

            remaining = content_length - bytes_sent
            if remaining <= 0:
                break
            if len(chunk) > remaining:
                chunk = chunk[:remaining]

            await response.write(chunk)
            bytes_sent += len(chunk)

        await response.write_eof()
        return response

    except Exception as e:
        return web.Response(text=f"Error: {str(e)}", status=500)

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
