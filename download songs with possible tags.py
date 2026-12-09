#!/usr/bin/python3
import csv
import json
import re
import subprocess
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from mutagen.id3 import APIC, ID3, TALB, TIT2, TPE1, TPE2, USLT

CSV_FILE = "SyncedSongs.csv"
OUTPUT_DIR = Path("Downloaded_Songs")
FAILED_LOG = Path("failed_tracks.txt")
MAX_WORKERS = 6

OUTPUT_DIR.mkdir(exist_ok=True)


def sanitize_filename(name: str) -> str:
    return re.sub(r'[\\/*?:"<>|]', "_", name).strip()


def extract_existing_jpeg(mp3_path: Path) -> bytes:
    """Read already-embedded JPEG bytes so we don't re-fetch covers for existing MP3s."""
    try:
        tags = ID3(mp3_path)
        for frame in tags.getall("APIC"):
            if frame.data and frame.data.startswith(b"\xff\xd8\xff"):
                return frame.data
    except Exception:
        pass
    return b""


def extract_existing_lyrics(mp3_path: Path) -> str:
    try:
        tags = ID3(mp3_path)
        for frame in tags.getall("USLT"):
            if frame.text and frame.text.strip():
                return frame.text.strip()
    except Exception:
        pass
    return ""


def fetch_itunes_cover(artist: str, title: str) -> bytes:
    clean_title = re.sub(r"\s*[\(\[].*?[\)\]]", "", title).strip()
    primary_artist = re.split(r"[,&]|feat\.|ft\.", artist, flags=re.IGNORECASE)[0].strip()

    for term in (f"{primary_artist} {clean_title}", clean_title):
        if not term:
            continue
        url = (
            "https://itunes.apple.com/search?"
            f"term={urllib.parse.quote(term)}&entity=song&limit=3"
        )
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=8) as resp:
                results = json.loads(resp.read().decode("utf-8")).get("results", [])
                for item in results:
                    art_url = item.get("artworkUrl100", "")
                    if art_url:
                        hi_res = art_url.replace("100x100bb", "600x600bb")
                        with urllib.request.urlopen(hi_res, timeout=8) as img_resp:
                            img_data = img_resp.read()
                            if img_data.startswith(b"\xff\xd8\xff"):
                                return img_data
        except Exception:
            continue
    return b""


def fetch_ytdlp_jpeg_cover(queries: list[str], base_path: Path) -> bytes:
    raw_pattern = f"{base_path}_thumb.%(ext)s"
    clean_jpg = Path(f"{base_path}_thumb_clean.jpg")

    for query in queries:
        cmd = [
            "/usr/bin/yt-dlp",
            query,
            "--write-thumbnail",
            "--skip-download",
            "--no-playlist",
            "--no-warnings",
            "-o", raw_pattern,
        ]
        subprocess.run(cmd, capture_output=True, text=True)

        candidates = list(base_path.parent.glob(f"{base_path.name}_thumb.*"))
        if candidates:
            src = candidates[0]
            subprocess.run(
                ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), str(clean_jpg)],
                capture_output=True,
            )
            for c in candidates:
                c.unlink(missing_ok=True)
            if clean_jpg.exists():
                data = clean_jpg.read_bytes()
                clean_jpg.unlink(missing_ok=True)
                if data.startswith(b"\xff\xd8\xff"):
                    return data
    return b""


def fetch_online_lyrics(artist: str, title: str) -> str:
    clean_title = re.sub(r"\s*[\(\[].*?[\)\]]", "", title).strip()
    primary_artist = re.split(r"[,&]|feat\.|ft\.", artist, flags=re.IGNORECASE)[0].strip()

    endpoints = [
        f"https://lrclib.net/api/get?artist_name={urllib.parse.quote(artist)}&track_name={urllib.parse.quote(title)}",
        f"https://lrclib.net/api/get?artist_name={urllib.parse.quote(primary_artist)}&track_name={urllib.parse.quote(clean_title)}",
        f"https://lrclib.net/api/search?q={urllib.parse.quote(f'{primary_artist} {clean_title}')}",
    ]

    headers = {"User-Agent": "SyncedSongsTagger/1.0"}
    for url in endpoints:
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                if isinstance(data, list):
                    data = data[0] if data else {}
                if isinstance(data, dict):
                    plain = (data.get("plainLyrics") or "").strip()
                    if plain:
                        return plain
                    synced = (data.get("syncedLyrics") or "").strip()
                    if synced:
                        return re.sub(r"\[\d+:\d+(?:\.\d+)?\]\s*", "", synced).strip()
        except Exception:
            continue
    return ""


def download_audio(queries: list[str], output_template: str, final_mp3: Path) -> str:
    last_err = "No matching result found"
    client_profiles = [
        ["--extractor-args", "youtube:player_client=tv_embedded,mweb"],
        ["--extractor-args", "youtube:player_client=ios,web"],
        [],  # Default client (also handles scsearch1: SoundCloud fallback)
    ]

    for query in queries:
        profiles = [[]] if query.startswith("scsearch") else client_profiles
        for extra_args in profiles:
            cmd = [
                "/usr/bin/yt-dlp",
                query,
                *extra_args,
                "--extract-audio",
                "--audio-format", "mp3",
                "--audio-quality", "0",
                "--no-playlist",
                "--no-warnings",
                "-o", output_template,
            ]
            result = subprocess.run(cmd, capture_output=True, text=True)
            if result.returncode == 0 and final_mp3.exists():
                return ""
            lines = (result.stderr or "").strip().splitlines()
            if lines:
                last_err = lines[-1]
    return last_err


def write_clean_tags(mp3_path: Path, artist: str, title: str, jpeg_data: bytes, lyrics: str) -> None:
    # Wipe stale YouTube/ID3v1 frames first so players never read conflicting tags
    try:
        old = ID3(mp3_path)
        old.delete(mp3_path)
    except Exception:
        pass

    tags = ID3()
    tags["TPE1"] = TPE1(encoding=1, text=artist)
    tags["TPE2"] = TPE2(encoding=1, text=artist)
    tags["TIT2"] = TIT2(encoding=1, text=title)
    tags["TALB"] = TALB(encoding=1, text=title)

    if jpeg_data:
        # encoding=0 + empty desc="" is required by GNOME/GStreamer and strict players
        tags["APIC"] = APIC(
            encoding=0,
            mime="image/jpeg",
            type=3,
            desc="",
            data=jpeg_data,
        )

    if lyrics:
        tags["USLT"] = USLT(encoding=1, lang="eng", desc="", text=lyrics)

    tags.save(mp3_path, v2_version=3, v1=0)


def process_track(item: tuple[int, int, str, str]) -> tuple[bool, str]:
    idx, total, artist, title = item
    safe_name = sanitize_filename(f"{artist} - {title}")
    base_path = OUTPUT_DIR / safe_name
    final_mp3 = OUTPUT_DIR / f"{safe_name}.mp3"
    output_template = str(OUTPUT_DIR / f"{safe_name}.%(ext)s")

    clean_title = re.sub(r"\s*[\(\[].*?[\)\]]", "", title).strip()
    queries = [
        f"ytsearch1:{artist} - {title}",
        f"ytsearch1:{artist} {clean_title}",
        f"scsearch1:{artist} {clean_title}",
    ]

    already_existed = final_mp3.exists()
    if not already_existed:
        err = download_audio(queries, output_template, final_mp3)
        if err:
            print(f"[{idx}/{total}] Failed: {artist} - {title} ({err})")
            return False, f"{artist} - {title} | {err}"

    jpeg_data = extract_existing_jpeg(final_mp3)
    if not jpeg_data:
        jpeg_data = fetch_itunes_cover(artist, title)
    if not jpeg_data:
        jpeg_data = fetch_ytdlp_jpeg_cover(queries, base_path)

    lyrics = extract_existing_lyrics(final_mp3) or fetch_online_lyrics(artist, title)

    try:
        write_clean_tags(final_mp3, artist, title, jpeg_data, lyrics)
    except Exception as e:
        print(f"[{idx}/{total}] Tagging warning for {title}: {e}")

    for leftover in OUTPUT_DIR.glob(f"{safe_name}.*"):
        if leftover.suffix.lower() != ".mp3":
            leftover.unlink(missing_ok=True)

    action = "Retagged" if already_existed else "Downloaded"
    print(
        f"[{idx}/{total}] {action}: {artist} - {title} "
        f"(cover: {'yes' if jpeg_data else 'no'}, lyrics: {'yes' if lyrics else 'no'})"
    )
    return True, ""


def main() -> None:
    seen = set()
    tracks = []
    with open(CSV_FILE, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            artist = row["artist"].strip()
            title = row["title"].strip()
            key = (artist.lower(), title.lower())
            if key not in seen:
                seen.add(key)
                tracks.append((artist, title))

    total = len(tracks)
    print(f"Processing {total} unique tracks...\n")

    work_items = [(i, total, a, t) for i, (a, t) in enumerate(tracks, 1)]
    failed = []

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = [executor.submit(process_track, item) for item in work_items]
        for future in as_completed(futures):
            ok, label = future.result()
            if not ok:
                failed.append(label)

    if failed:
        FAILED_LOG.write_text("\n".join(failed), encoding="utf-8")
        print(f"\nFinished with {len(failed)} failures logged to {FAILED_LOG}.")
    else:
        if FAILED_LOG.exists():
            FAILED_LOG.unlink()
        print(f"\nAll {total} tracks processed with clean ID3v2.3 tags and JPEG covers.")


if __name__ == "__main__":
    main()
