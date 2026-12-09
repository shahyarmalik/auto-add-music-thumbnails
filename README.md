## Automatic Thumbnail Generator for Downloaded YouTube Songs

Since I usually download songs from YouTube to my local drive, the downloaded audio files often do not include their thumbnails (album art).

To solve this problem, I created a Python script that automatically downloads and assigns thumbnails for all the songs in a folder.

### How to Use

1. Clone this repository:
   ```bash
   git clone https://github.com/shahyarmalik/auto-add-music-thumbnails.git
2. Open the script and update the "MUSIC_FOLDER" or "any required paths" variable with the path to your local music directory.
3. Run the script.

As for the "download songs with possible tags.py" script, it requires Python 3, so you can execute it with this command
 ```bash
 /usr/bin/python3 download_songs.py && rm -rf ~/.cache/thumbnails/* && nautilus -q
 ```
And for the "download_videos_songs.py" script, it requires Python 3, so you can execute it with this command
 ```bash
/usr/bin/python3 download_videos_songs.py
 ```
The script will automatically process all audio files in the folder and add the appropriate thumbnails.
