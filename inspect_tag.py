import sys
import os
from mutagen.easyid3 import EasyID3
from mutagen.flac import FLAC
from mutagen.mp3 import MP3

def echo_tags(file_path):
    if not os.path.exists(file_path):
        print(f"Error: File '{file_path}' not found.")
        return

    ext = os.path.splitext(file_path)[1].lower()
    
    print(f"--- Metadata for: {os.path.basename(file_path)} ---")
    
    try:
        if ext == ".mp3":
            # EasyID3 handles the standard tags like artist, title, album
            tags = EasyID3(file_path)
            # We also grab the raw MP3 object to see technical info like bitrate/length
            audio = MP3(file_path)
        elif ext == ".flac":
            tags = FLAC(file_path)
            audio = tags
        else:
            print(f"Unsupported extension: {ext}")
            return

        # Echo Technical Info
        print(f"Length: {int(audio.info.length // 60)}:{int(audio.info.length % 60):02d}")
        print(f"Bitrate: {int(audio.info.bitrate / 1000)} kbps")
        print("-" * 30)

        # Echo Metadata Tags
        if not tags:
            print("No tags found in this file.")
        else:
            for tag, value in tags.items():
                # Value is usually a list, so we join it for a cleaner print
                print(f"{tag:15}: {', '.join(value)}")

    except Exception as e:
        print(f"Error reading tags: {e}")

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python inspect_tags.py <path_to_audio_file>")
    else:
        echo_tags(sys.argv[1])