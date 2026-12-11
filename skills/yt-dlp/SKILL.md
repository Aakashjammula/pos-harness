---
name: yt-dlp
description: Download videos, audio, subtitles, or metadata from YouTube and other video sites using yt-dlp. Use when asked to download a video/audio, check available resolutions, or fetch video info/subtitles.
default: on
---

# yt-dlp — Video, Audio & Metadata

Run `yt-dlp` via the shell tool (prefer `yt-dlp` if on PATH, else `uvx yt-dlp`). No MCP server is needed.

## Core Rules

1. **Save inside `./downloads/`**: Always `mkdir -p downloads` and pass `-P downloads` so files stay inside the current sandboxed folder (never write outside `./`).
2. **Single videos only by default**: Always pass `--no-playlist` unless the user explicitly asks for a whole playlist.
3. **Safety caps**: Always pass `--max-filesize 2G` and `--match-filter "!is_live"` (refuse live streams and huge files).
4. **Network required**: If the command fails with DNS/network errors, the chat's sandbox is blocking internet — ask the user to switch the chat's **Sandbox** picker to **`network`** and retry.
5. **Keep output quiet**: Use `--no-progress --no-warnings` so terminal output does not waste context tokens.

## Quick Command Reference

| Task | Command |
|---|---|
| Get video metadata (JSON) | `yt-dlp --no-playlist --dump-single-json --no-warnings "<URL>"` |
| List available formats | `yt-dlp --no-playlist -F --no-warnings "<URL>"` |
| Download best video (H.264/AAC MP4) | `mkdir -p downloads && yt-dlp --no-playlist --no-progress --max-filesize 2G --match-filter "!is_live" -S "res,vcodec:h264,acodec:aac" --merge-output-format mp4 -P downloads -o "%(title).120B [%(id)s].%(ext)s" "<URL>"` |
| Download specific resolution (e.g. 720p) | Add `-S "res:720,vcodec:h264,acodec:aac"` to the command above |
| Download audio only (MP3) | `mkdir -p downloads && yt-dlp --no-playlist --no-progress --max-filesize 2G --match-filter "!is_live" -x --audio-format mp3 -P downloads -o "%(title).120B [%(id)s].%(ext)s" "<URL>"` |
| Download subtitles / transcript only | `mkdir -p downloads && yt-dlp --no-playlist --skip-download --write-subs --write-auto-subs --sub-langs "en.*" --sub-format vtt -P downloads "<URL>"` |

*(If `yt-dlp` is not found on PATH, replace `yt-dlp` with `uvx yt-dlp`.)*

## Common Pitfalls

- **Missing `ffmpeg`**: Merging high-res video+audio or converting to MP3 requires `ffmpeg`. If missing, fall back to `-f "best[ext=mp4]/best"` (single-file stream) and tell the user.
- **YouTube bot / sign-in error**: Do not retry in a loop — report the error cleanly to the user.
- **After downloading**: Report the saved filename and size inside `downloads/` using `ls -lh downloads/`.
