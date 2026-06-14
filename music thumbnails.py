import os
import re
import stat
import json
import time
import random
import subprocess
import requests
from urllib.parse import quote
from concurrent.futures import ThreadPoolExecutor, as_completed
from threading import Lock
from mutagen.mp3 import MP3
from mutagen.mp4 import MP4, MP4Cover
from mutagen.id3 import ID3, APIC
from mutagen import File as MutagenFile

# ── CONFIG ────────────────────────────────────────────────────────────────────
MUSIC_FOLDER        = r"D:\Music"
SUPPORTED_EXTENSIONS = (".mp3", ".m4a", ".wav", ".wma", ".flac", ".ogg")

# Concurrency: 4–6 is a safe sweet spot; raise to 8 if your net is fast
MAX_WORKERS   = 5
# Seconds to wait between requests PER worker (jittered ±50%)
BASE_DELAY    = 1.5
# Max attempts per song before giving up
MAX_RETRIES   = 3
# Progress file – survives crashes; already-done songs are skipped on re-run
PROGRESS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "artwork_progress.json")
# ─────────────────────────────────────────────────────────────────────────────

progress_lock = Lock()

# ── PROGRESS HELPERS ──────────────────────────────────────────────────────────

def load_progress() -> dict:
    if os.path.exists(PROGRESS_FILE):
        try:
            with open(PROGRESS_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}

def save_progress(progress: dict, path: str, status: str):
    with progress_lock:
        progress[path] = status
        try:
            with open(PROGRESS_FILE, "w", encoding="utf-8") as f:
                json.dump(progress, f, indent=2)
        except Exception:
            pass

# ── QUERY CLEANING ────────────────────────────────────────────────────────────

def remove_bitrate(text: str) -> str:
    return re.sub(r"\(\s*\d+\s*(k|kbps)?\s*\)", "", text, flags=re.IGNORECASE).strip()

_NOISE = re.compile(
    r"\b(\d{2,4}[kKmM]\s*(subs?|subscribers?|views?|special)?|"
    r"vol\w*\s*\d+|ep\s*\d+|part\s*\d+|special|type beats?|mix|"
    r"compilation|playlist|official|lyrics?|audio|video|ft|feat|remix|prod)\b",
    flags=re.IGNORECASE
)

def clean_for_youtube(text: str) -> str:
    text = remove_bitrate(text)
    text = re.sub(r"[_]+", " ", text)
    text = re.sub(r"[^a-zA-Z0-9\s$&]", " ", text)
    text = _NOISE.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()

# ── YOUTUBE SEARCH (with retry + back-off) ────────────────────────────────────

_HEADERS = {"User-Agent": "Mozilla/5.0"}
_QUALITY  = ["maxresdefault", "sddefault", "hqdefault", "mqdefault", "default"]

def search_youtube(query: str) -> str | None:
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            delay = BASE_DELAY * (0.5 + random.random())   # jitter
            time.sleep(delay)

            r = requests.get(
                f"https://www.youtube.com/results?search_query={quote(query)}",
                headers=_HEADERS,
                timeout=15
            )
            if r.status_code == 429:
                wait = 10 * attempt
                print(f"   [rate-limited] waiting {wait}s …")
                time.sleep(wait)
                continue

            match = re.search(r'"videoId":"([a-zA-Z0-9_-]{11})"', r.text)
            if not match:
                return None

            video_id = match.group(1)
            for quality in _QUALITY:
                thumb_url = f"https://img.youtube.com/vi/{video_id}/{quality}.jpg"
                chk = requests.get(thumb_url, timeout=10)
                if chk.status_code == 200 and len(chk.content) > 1000:
                    return thumb_url

        except requests.exceptions.RequestException as e:
            if attempt < MAX_RETRIES:
                wait = 5 * attempt
                print(f"   [network error] {e} – retry {attempt}/{MAX_RETRIES} in {wait}s")
                time.sleep(wait)
            else:
                print(f"   [failed] {e}")

    return None

# ── WMA → M4A CONVERSION ─────────────────────────────────────────────────────

def unlock_file(path: str):
    try:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
    except Exception:
        pass

def convert_wma_to_m4a(wma_path: str) -> str | None:
    m4a_path = os.path.splitext(wma_path)[0] + ".m4a"
    try:
        result = subprocess.run(
            ["ffmpeg", "-y", "-i", wma_path, "-c:a", "aac", "-q:a", "2", m4a_path],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL
        )
        if result.returncode == 0 and os.path.exists(m4a_path):
            os.remove(wma_path)
            return m4a_path
        return None
    except FileNotFoundError:
        print("   [ffmpeg not found] Install from https://ffmpeg.org/download.html")
        return None

# ── ARTWORK EMBEDDING ─────────────────────────────────────────────────────────

def embed_artwork(file_path: str, image_url: str) -> bool:
    try:
        response = requests.get(image_url, timeout=15)
        if response.status_code != 200:
            return False
        image_data = response.content

        ext = os.path.splitext(file_path)[1].lower()

        if ext == ".wma":
            unlock_file(file_path)
            file_path = convert_wma_to_m4a(file_path)
            if not file_path:
                return False
            ext = ".m4a"

        unlock_file(file_path)

        if ext in (".m4a", ".mp4", ".aac"):
            audio = MP4(file_path)
            audio["covr"] = [MP4Cover(image_data, imageformat=MP4Cover.FORMAT_JPEG)]
            audio.save()
            return True

        if ext == ".mp3":
            audio = MP3(file_path, ID3=ID3)
            if audio.tags is None:
                audio.add_tags()
            audio.tags.delall("APIC")
            audio.tags.add(
                APIC(encoding=3, mime="image/jpeg", type=3, desc="Cover", data=image_data)
            )
            audio.save(v2_version=3)
            return True

        if ext in (".wav", ".flac", ".ogg"):
            audio = MutagenFile(file_path)
            if audio is None:
                return False
            if not audio.tags:
                audio.add_tags()
            if hasattr(audio.tags, "add"):
                audio.tags.delall("APIC")
                audio.tags.add(
                    APIC(encoding=3, mime="image/jpeg", type=3, desc="Cover", data=image_data)
                )
                audio.save()
                return True
            return False

    except Exception as e:
        print(f"   [embed error] {e}")
        return False

# ── PER-FILE WORKER ───────────────────────────────────────────────────────────

def process_file(file_path: str, progress: dict) -> str:
    """Returns 'ok', 'no_result', 'failed', or 'skipped'."""
    if progress.get(file_path) == "ok":
        return "skipped"

    filename = os.path.basename(file_path)
    query    = clean_for_youtube(os.path.splitext(filename)[0])

    print(f"  Searching: {query}")
    url = search_youtube(query)

    if not url:
        print(f"  [no result]  {filename}")
        save_progress(progress, file_path, "no_result")
        return "no_result"

    success = embed_artwork(file_path, url)
    status  = "ok" if success else "failed"
    icon    = "✓" if success else "✗"
    print(f"  {icon} {filename}")
    save_progress(progress, file_path, status)
    return status

# ── MAIN ──────────────────────────────────────────────────────────────────────

def process_music(folder: str):
    print(f"\n Scanning: {folder}")

    if not os.path.exists(folder):
        print("ERROR: Folder not found. Check MUSIC_FOLDER.")
        return

    music_files = [
        os.path.join(root, f)
        for root, _, files in os.walk(folder)
        for f in files
        if os.path.splitext(f)[1].lower() in SUPPORTED_EXTENSIONS
    ]

    progress = load_progress()

    done     = sum(1 for p in music_files if progress.get(p) == "ok")
    todo     = [p for p in music_files if progress.get(p) != "ok"]

    print(f"  Total music files : {len(music_files)}")
    print(f"  Already done      : {done}")
    print(f"  To process        : {len(todo)}")
    print(f"  Workers           : {MAX_WORKERS}\n")

    if not todo:
        print("Nothing to do – all songs already have artwork!")
        return

    results = {"ok": 0, "no_result": 0, "failed": 0, "skipped": 0}

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        futures = {pool.submit(process_file, p, progress): p for p in todo}
        for i, future in enumerate(as_completed(futures), 1):
            status = future.result()
            results[status] = results.get(status, 0) + 1
            if i % 25 == 0:
                print(f"\n  ── Progress: {i}/{len(todo)} ──\n")

    print("\n════════════════════════════")
    print(f"  Done       : {results['ok']}")
    print(f"  No result  : {results['no_result']}")
    print(f"  Failed     : {results['failed']}")
    print(f"  Skipped    : {results['skipped']}")
    print(f"  Progress saved to: {PROGRESS_FILE}")
    print("════════════════════════════\n")


if __name__ == "__main__":
    process_music(MUSIC_FOLDER)
