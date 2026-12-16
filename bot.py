"""Navo - qo'shiq, konsert va video yuklovchi Telegram bot."""
import asyncio
import glob
import html
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import tempfile
from urllib.parse import quote, urlparse
from urllib.request import urlopen

from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.exceptions import TelegramRetryAfter
from aiogram.filters import Command, CommandStart
from aiogram.types import (CallbackQuery, FSInputFile, InlineKeyboardButton,
                           InlineKeyboardMarkup, KeyboardButton, Message,
                           ReplyKeyboardMarkup)
from yt_dlp import YoutubeDL

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("navo")

PART_LIMIT = 48 * 1024 * 1024          # Telegram bot 50 MB gacha yuboradi
MAX_SOURCE = 1900 * 1024 * 1024         # bitta fayl uchun eng katta hajm
COOKIES_SOURCE = os.getenv("COOKIES_FILE", "/etc/secrets/cookies.txt")
ALLOWED = ("youtube.com", "youtu.be", "instagram.com", "tiktok.com",
           "soundcloud.com", "facebook.com", "fb.watch", "twitter.com",
           "x.com", "pinterest.com", "pin.it", "vk.com")
IMAGE_EXT = (".jpg", ".jpeg", ".png", ".webp")

dp = Dispatcher()
queue = asyncio.Semaphore(1)           # bepul serverda bittadan yuklaymiz
links: dict[str, str] = {}             # tugma kaliti -> havola

MENU = ReplyKeyboardMarkup(
    keyboard=[[KeyboardButton(text="🔎 Qo'shiq qidirish"),
               KeyboardButton(text="🎤 Konsert qidirish")],
              [KeyboardButton(text="ℹ️ Yordam")]],
    resize_keyboard=True,
)
concert_mode: set[int] = set()
found: dict[str, tuple[str, float]] = {}   # havola -> (nomi, davomiyligi)


def title_of(url: str) -> tuple[str, float]:
    if url in found:
        return found[url]
    try:    # tashlangan YouTube havolasining nomini olamiz
        api = "https://www.youtube.com/oembed?format=json&url=" + quote(url, safe="")
        with urlopen(api, timeout=20) as reply:
            return json.load(reply)["title"], 0
    except Exception:
        return "", 0


def soundcloud_backup(url: str, folder: str) -> tuple[list[str], str]:
    """YouTube to'ssa, shu nomli yozuvni SoundCloud'dan qidiradi."""
    title, length = title_of(url)
    if not title:
        return [], ""
    opts = base_options() | {"extract_flat": True}
    items = []
    for query in clean_titles(title):
        with YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"scsearch10:{query}", download=False)
        # 30 soniyalik parcha va ancha qisqa yozuvlarni olmaymiz
        items = [e for e in info.get("entries", []) if e
                 and (e.get("duration") or 0) >= max(60, length * 0.8)]
        if items:
            break
    for item in items[:3]:
        target = tempfile.mkdtemp(dir=folder)
        try:
            files = download(item["url"], "mp3", target)
        except Exception as error:
            log.warning("SoundCloud: %s", error)
            continue
        if files:
            return files, item.get("title") or title
    return [], ""


def remember(url: str) -> str:
    key = secrets.token_hex(6)
    links[key] = url
    while len(links) > 2000:
        links.pop(next(iter(links)))
    return key


def allowed(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return any(host == d or host.endswith("." + d) for d in ALLOWED)


def base_options(folder: str | None = None) -> dict:
    opts = {"quiet": True, "no_warnings": True, "noplaylist": True,
            "socket_timeout": 30, "retries": 5}
    if os.path.exists(COOKIES_SOURCE):
        # Secret fayl faqat o'qiladi, yt-dlp esa unga yozadi - nusxa olamiz
        copy = os.path.join(folder or tempfile.gettempdir(), "cookies.txt")
        shutil.copyfile(COOKIES_SOURCE, copy)
        opts["cookiefile"] = copy
    return opts


def search(query: str, concert: bool) -> list[dict]:
    """YouTube va SoundCloud natijalarini birga qaytaradi."""
    if concert:
        query += " konsert"
    results = {}
    for prefix in ("ytsearch", "scsearch"):
        try:
            opts = base_options() | {"extract_flat": True}
            with YoutubeDL(opts) as ydl:
                info = ydl.extract_info(f"{prefix}20:{query}", download=False)
            items = [e for e in info.get("entries", []) if e and e.get("url")]
            if prefix == "scsearch":    # 30 soniyalik parchalarni olib tashlaymiz
                items = [e for e in items if (e.get("duration") or 0) >= 60]
            if concert:    # 15 daqiqadan uzunlari birinchi chiqadi
                items.sort(key=lambda e: (e.get("duration") or 0) < 900)
            results[prefix] = items
        except Exception as error:
            log.warning("%s qidiruvi ishlamadi: %s", prefix, error)
    sc = results.get("scsearch", [])[:5]
    for item in sc:
        item["source"] = "sc"
    return sc + results.get("ytsearch", [])[:10 - len(sc)]


def clean_titles(title: str) -> list[str]:
    """"Nomi (Official Music Video) 2008 | ..." dan sodda so'rovlar yasaydi."""
    text = re.sub(r"[(\[{].*?([)\]}]|$)", " ", title)
    text = re.sub(r"(?i)\b(official|music|video|clip|klip|audio|hd|4k|mp3|"
                  r"premyera|yangi|\d{4}|yil)\b", " ", text)
    text = " ".join(text.split("|")[0].split())
    words = re.findall(r"[\w'ʻʼ‘’]+", text)
    queries = [title, text, " ".join(words[:4])]
    return list(dict.fromkeys(q for q in queries if q))


def download(url: str, kind: str, folder: str) -> list[str]:
    opts = base_options(folder) | {
        "outtmpl": os.path.join(folder, "%(title).80B [%(id)s].%(ext)s"),
        "max_filesize": MAX_SOURCE,
    }
    if kind == "mp3":
        opts["format"] = "bestaudio/best"
        opts["postprocessors"] = [{"key": "FFmpegExtractAudio",
                                   "preferredcodec": "mp3",
                                   "preferredquality": "128"}]
    else:
        h = int(kind)
        opts["format"] = (f"bv*[height<={h}][vcodec^=avc]+ba[ext=m4a]/"
                          f"b[height<={h}][ext=mp4]/bv*[height<={h}]+ba/b")
        opts["merge_output_format"] = "mp4"
    with YoutubeDL(opts) as ydl:
        ydl.download([url])
    return result_files(folder)


def download_photos(url: str, folder: str) -> list[str]:
    command = ["gallery-dl", "-D", folder, "--range", "1-10"]
    if os.path.exists(COOKIES_SOURCE):
        copy = os.path.join(folder, "cookies.txt")
        shutil.copyfile(COOKIES_SOURCE, copy)
        command += ["--cookies", copy]
    subprocess.run(command + [url], check=True, timeout=180)
    return result_files(folder)


def result_files(folder: str) -> list[str]:
    return sorted(
        os.path.join(folder, name) for name in os.listdir(folder)
        if name != "cookies.txt" and not name.endswith((".part", ".ytdl"))
    )


def duration_of(path: str) -> float:
    out = subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", path])
    return float(out)


def split(path: str, limit: int = PART_LIMIT) -> list[str]:
    """Katta audio/videoni sifatini o'zgartirmay bo'laklarga bo'ladi."""
    size = os.path.getsize(path)
    if size <= limit:
        return [path]
    ext = os.path.splitext(path)[1]
    folder = tempfile.mkdtemp(dir=os.path.dirname(path))
    seconds = duration_of(path) * limit / size * 0.92
    for _ in range(5):
        for old in glob.glob(os.path.join(folder, "*")):
            os.remove(old)
        subprocess.run(
            ["ffmpeg", "-v", "error", "-i", path, "-map", "0:v:0?",
             "-map", "0:a:0?", "-c", "copy", "-f", "segment",
             "-segment_time", str(max(seconds, 1)), "-reset_timestamps", "1",
             os.path.join(folder, f"qism_%03d{ext}")],
            check=True)
        parts = sorted(glob.glob(os.path.join(folder, "*")))
        if all(os.path.getsize(p) <= limit for p in parts):
            return parts
        seconds *= 0.7
    raise RuntimeError("Faylni bo'lib bo'lmadi")


@dp.message(CommandStart())
async def start(message: Message):
    await message.answer(
        "🎵 <b>Navo</b> botiga xush kelibsiz!\n\n"
        "• Qo'shiq yoki xonanda nomini yozing\n"
        "• Konsert uchun 🎤 tugmasini bosing\n"
        "• YouTube, Instagram, TikTok havolasini tashlang\n\n"
        "Katta fayllar qismlarga bo'lib yuboriladi.",
        reply_markup=MENU)


@dp.message(Command("help"))
@dp.message(F.text == "ℹ️ Yordam")
async def help_(message: Message):
    await start(message)


@dp.message(F.text == "🔎 Qo'shiq qidirish")
async def song_mode(message: Message):
    concert_mode.discard(message.chat.id)
    await message.answer("Qo'shiq yoki xonanda nomini yozing:")


@dp.message(F.text == "🎤 Konsert qidirish")
async def concert_search(message: Message):
    concert_mode.add(message.chat.id)
    await message.answer("Qaysi xonandaning konsertini qidiray?")


def format_buttons(key: str) -> InlineKeyboardMarkup:
    url = links.get(key, "")
    if "soundcloud." in url:    # SoundCloud'da faqat audio bor
        return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
            text="🎵 MP3", callback_data=f"d:mp3:{key}")]])
    photos = not any(s in url for s in ("youtube.", "youtu.be", "soundcloud."))
    def button(text, kind):
        return InlineKeyboardButton(text=text, callback_data=f"d:{kind}:{key}")
    return InlineKeyboardMarkup(inline_keyboard=[
        [button("🎵 MP3", "mp3")],
        [button("🎬 360p", "360"), button("🎬 720p", "720")],
    ] + ([[button("🖼 Rasm", "img")]] if photos else []))


@dp.message(F.text)
async def on_text(message: Message):
    text = message.text.strip()
    if text.startswith(("http://", "https://")):
        url = text.split()[0]
        if not allowed(url):
            await message.answer("Bu sayt qo'llab-quvvatlanmaydi.")
            return
        await message.answer("Qaysi ko'rinishda yuklay?",
                             reply_markup=format_buttons(remember(url)))
        return

    wait = await message.answer("🔎 Qidiryapman...")
    items = await asyncio.to_thread(
        search, text[:100], message.chat.id in concert_mode)
    if not items:
        await wait.edit_text("Hech narsa topilmadi yoki sayt javob bermadi.")
        return
    rows = []
    for item in items:
        found[item["url"]] = (item.get("title") or "", item.get("duration") or 0)
        while len(found) > 2000:
            found.pop(next(iter(found)))
        total = int(item.get("duration") or 0)
        h, rest = divmod(total, 3600)
        m, s = divmod(rest, 60)
        length = f"{h}:{m:02}:{s:02}" if h else f"{m}:{s:02}"
        title = (item.get("title") or "Nomsiz")[:48]
        rows.append([InlineKeyboardButton(
            text=("☁️ " if item.get("source") == "sc" else "▶️ ")
            + f"{title} ({length})",
            callback_data=f"p:{remember(item['url'])}")])
    await wait.edit_text("Tanlang (☁️ belgilisi ishonchliroq yuklanadi):",
                         reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


@dp.callback_query(F.data.startswith("p:"))
async def picked(call: CallbackQuery):
    key = call.data.split(":")[1]
    await call.answer()
    if key not in links:
        await call.message.answer("Eskirgan tugma, qaytadan qidiring.")
        return
    await call.message.answer("Qaysi ko'rinishda yuklay?",
                              reply_markup=format_buttons(key))


@dp.callback_query(F.data.startswith("d:"))
async def get_file(call: CallbackQuery):
    _, kind, key = call.data.split(":")
    await call.answer()
    url = links.get(key)
    if not url:
        await call.message.answer("Eskirgan tugma, havolani qayta yuboring.")
        return
    status = await call.message.answer("⏳ Navbatda...")
    async with queue:
        with tempfile.TemporaryDirectory() as folder:
            try:
                await status.edit_text("⬇️ Yuklanyapti, konsert bo'lsa uzoqroq kuting...")
                if kind == "img":
                    files = await asyncio.to_thread(download_photos, url, folder)
                else:
                    files = await asyncio.to_thread(download, url, kind, folder)
                if not files:
                    await status.edit_text("Fayl olinmadi (1900 MB dan katta bo'lishi mumkin).")
                    return
                await status.edit_text("📤 Yuborilyapti...")
                for path in files:
                    await send(call.message, path)
                await status.delete()
            except Exception as error:
                log.exception("Yuklashda xato")
                reason = str(error)
                blocked = "Sign in" in reason or "login" in reason.lower()
                youtube = "youtu" in (urlparse(url).hostname or "")
                if blocked and youtube:
                    try:
                        await status.edit_text("YouTube to'sdi, boshqa manbadan qidiryapman...")
                        files, name = await asyncio.to_thread(
                            soundcloud_backup, url, folder)
                        if files:
                            await call.message.answer(
                                "ℹ️ SoundCloud'dan MP3 topildi (boshqa variant "
                                "bo'lishi mumkin): " + html.escape(name))
                            for path in files:
                                await send(call.message, path)
                            await status.delete()
                            return
                    except Exception:
                        log.exception("Zaxira manba ishlamadi")
                    await status.edit_text(
                        "YouTube to'sdi va boshqa manbada topilmadi. "
                        "Ro'yxatdan ☁️ belgilisini tanlang yoki cookies.txt qo'shing.")
                elif blocked:
                    await status.edit_text("Sayt akkaunt talab qilyapti (cookies.txt kerak).")
                else:
                    await status.edit_text("Yuklab bo'lmadi: " + html.escape(reason[-300:]))


async def send(message: Message, path: str):
    ext = os.path.splitext(path)[1].lower()
    name = os.path.splitext(os.path.basename(path))[0]
    if ext in IMAGE_EXT:
        await message.answer_document(FSInputFile(path))
        return
    parts = await asyncio.to_thread(split, path)
    if len(parts) > 1:
        os.remove(path)    # diskda joy bo'shatamiz
    for number, part in enumerate(parts, 1):
        title = name if len(parts) == 1 else f"{name} ({number}/{len(parts)})"
        file = FSInputFile(part, filename=title + os.path.splitext(part)[1])
        while True:
            try:
                if ext == ".mp3":
                    await message.answer_audio(file, title=title,
                                               request_timeout=900)
                elif ext == ".mp4":
                    await message.answer_video(file, caption=html.escape(title),
                                               supports_streaming=True,
                                               request_timeout=900)
                else:
                    await message.answer_document(file, request_timeout=900)
                break
            except TelegramRetryAfter as error:    # Telegram "sekinroq" desa
                await asyncio.sleep(error.retry_after + 1)
        os.remove(part)


async def health_server():
    """Render bepul 'Web Service' uchun port ochadi."""
    app = web.Application()
    app.router.add_get("/", lambda _: web.Response(text="Navo ishlayapti"))
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(os.getenv("PORT", "10000"))).start()


async def main():
    token = os.getenv("BOT_TOKEN")
    if not token:
        raise SystemExit("BOT_TOKEN o'rnatilmagan")
    bot = Bot(token)
    await health_server()
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
