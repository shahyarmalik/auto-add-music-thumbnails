#!/usr/bin/python3
import csv
import os
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

CSV_FILE = "SyncedSongs.csv"
OUTPUT_DIR = Path("Downloaded_Videos")
FAILED_LOG = Path("failed_videos.txt")
MAX_WORKERS = 6

OUTPUT_DIR.mkdir(exist_ok=True)


def resolve_ytdlp() -> tuple[str, str]:
    local_bin = Path.home() / ".local/bin/yt-dlp"
    ytdlp_bin = str(local_bin) if local_bin.exists() else (shutil.which("yt-dlp") or "/usr/bin/yt-dlp")
    try:
        version = subprocess.check_output([ytdlp_bin, "--version"], text=True).strip()
    except Exception:
        version = "unknown"
    return ytdlp_bin, version


YTDLP_BIN, YTDLP_VERSION = resolve_ytdlp()


def sanitize(name: str) -> str:
    return re.sub(r'[\\/*?:"<>|]', "_", name).strip()


def download_video(item: tuple[int, int, str, str]) -> tuple[bool, str]:
    idx, total, artist, title = item
    filename = sanitize(f"{artist} - {title}")
    out_mp4 = OUTPUT_DIR / f"{filename}.mp4"

    if out_mp4.exists():
        print(f"[{idx}/{total}] Skipped: {filename}")
        return True, ""

    clean_title = re.sub(r"\s*[\(\[].*?[\)\]]", "", title).strip()
    attempts = [
        (f"ytsearch1:{artist} - {title} official video", []),
        (f"ytsearch1:{artist} - {title}", []),
        (f"ytsearch1:{artist} {clean_title}", ["--cookies-from-browser", "chrome"]),
        (f"ytsearch1:{title} {artist}", []),
        (f"ytsearch1:{clean_title}", []),
    ]

    if YTDLP_VERSION.startswith("2024."):
        format_arg = "best[height<=1080][ext=mp4]/best[height<=1080]/best"
    else:
        format_arg = "bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/bestvideo[height<=1080]+bestaudio/best[height<=1080]"

    last_err = "No matching video found"
    for query, extra_args in attempts:
        cmd = [
            YTDLP_BIN,
            query,
            *extra_args,
            "-f", format_arg,
            "--merge-output-format", "mp4",
            "--concurrent-fragments", "8",
            "--no-playlist",
            "--no-warnings",
            "-o", str(OUTPUT_DIR / f"{filename}.%(ext)s"),
        ]

        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode == 0 and out_mp4.exists():
            print(f"[{idx}/{total}] Done: {filename}")
            return True, ""

        lines = (res.stderr or "").strip().splitlines()
        if lines:
            last_err = lines[-1]

    print(f"[{idx}/{total}] Failed: {filename} ({last_err})")
    return False, f"{artist} - {title} | {last_err}"


def main() -> None:
    seen, tracks = set(), []
    with open(CSV_FILE, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            a, t = row["artist"].strip(), row["title"].strip()
            if (a.lower(), t.lower()) not in seen:
                seen.add((a.lower(), t.lower()))
                tracks.append((a, t))

    total = len(tracks)
    print(f"Using {YTDLP_BIN} (v{YTDLP_VERSION}) for {total} videos ({MAX_WORKERS} parallel workers)...\n")

    work = [(i, total, a, t) for i, (a, t) in enumerate(tracks, 1)]
    failed = []

    try:
        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
            for fut in as_completed(pool.submit(download_video, w) for w in work):
                ok, label = fut.result()
                if not ok:
                    failed.append(label)
    except KeyboardInterrupt:
        print("\nCancelled by user.")
        os._exit(1)

    if failed:
        FAILED_LOG.write_text("\n".join(failed), encoding="utf-8")
        print(f"\nDone with {len(failed)} failures saved to {FAILED_LOG}.")
    else:
        FAILED_LOG.unlink(missing_ok=True)
        print(f"\nAll {total} videos downloaded.")


if __name__ == "__main__":
    main()
