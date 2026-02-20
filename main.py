"""
VideoDownloader Backend API
============================
Self-hosted yt-dlp REST API for the VideoDownloader Android app.

Requirements:
    pip install fastapi uvicorn yt-dlp python-multipart httpx

Run:
    uvicorn main:app --host 0.0.0.0 --port 8000
"""

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse, JSONResponse
import yt_dlp
import asyncio
import os
import tempfile
import subprocess
from typing import Optional
from urllib.parse import quote

app = FastAPI(
    title="VideoDownloader API",
    description="yt-dlp powered video info and download API",
    version="2.0.0"
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# ─── YDL Options ─────────────────────────────────────────────────────────────

BASE_YDL_OPTS = {
    "quiet": True,
    "no_warnings": True,
    "socket_timeout": 30,
    "http_headers": {
        "User-Agent": "Mozilla/5.0 (Linux; Android 11) AppleWebKit/537.36"
    }
}

QUALITY_FORMAT_MAP = {
    "2160p": "bestvideo[height<=2160][ext=mp4]+bestaudio[ext=m4a]/best[height<=2160][ext=mp4]/best",
    "1080p": "bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/best[height<=1080][ext=mp4]/best",
    "720p":  "bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]/best[height<=720][ext=mp4]/best",
    "480p":  "bestvideo[height<=480][ext=mp4]+bestaudio[ext=m4a]/best[height<=480][ext=mp4]/best",
    "360p":  "bestvideo[height<=360][ext=mp4]+bestaudio[ext=m4a]/best[height<=360][ext=mp4]/best",
}

# ─── Health Check ─────────────────────────────────────────────────────────────

@app.get("/health")
async def health():
    return {"status": "ok", "version": "2.0.0"}


# ─── Video Info ───────────────────────────────────────────────────────────────

@app.get("/info")
async def get_video_info(url: str = Query(...)):
    """Extract video metadata and available formats."""
    try:
        opts = {**BASE_YDL_OPTS}
        loop = asyncio.get_event_loop()

        def extract():
            with yt_dlp.YoutubeDL(opts) as ydl:
                return ydl.extract_info(url, download=False)

        info = await loop.run_in_executor(None, extract)

        if not info:
            raise HTTPException(status_code=404, detail="Could not extract video info")

        # Build clean format list pointing to OUR download endpoint
        formats = []
        base_url = os.environ.get("RAILWAY_PUBLIC_DOMAIN", "")
        if base_url:
            base_url = f"https://{base_url}"

        # Add standard quality options
        video_qualities = ["2160p", "1080p", "720p", "480p", "360p"]
        for quality in video_qualities:
            formats.append({
                "format_id": quality,
                "quality": quality,
                "ext": "mp4",
                "filesize": 0,
                "vcodec": "avc1",
                "acodec": "mp4a",
                "vbr": 0,
                "abr": 0,
                "url": f"{base_url}/stream?url={quote(url)}&quality={quality}&type=video",
                "width": 0,
                "height": int(quality.replace("p", ""))
            })

        # Audio formats
        for fmt in ["mp3", "m4a"]:
            formats.append({
                "format_id": f"audio_{fmt}",
                "quality": f"Audio Only ({fmt.upper()})",
                "ext": fmt,
                "filesize": 0,
                "vcodec": "none",
                "acodec": fmt,
                "vbr": 0,
                "abr": 128,
                "url": f"{base_url}/stream?url={quote(url)}&quality=audio&type={fmt}",
                "width": 0,
                "height": 0
            })

        return {
            "success": True,
            "data": {
                "id": info.get("id", ""),
                "title": info.get("title", ""),
                "description": (info.get("description") or "")[:500],
                "thumbnail": info.get("thumbnail", ""),
                "duration": info.get("duration", 0),
                "uploader": info.get("uploader", "") or info.get("channel", ""),
                "formats": formats
            }
        }

    except yt_dlp.utils.DownloadError as e:
        error_msg = str(e)
        if "Private" in error_msg:
            detail = "This video is private"
        elif "age" in error_msg.lower():
            detail = "Age-restricted content"
        else:
            detail = "Could not extract video info"
        raise HTTPException(status_code=422, detail=detail)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# ─── Stream/Download ──────────────────────────────────────────────────────────

@app.get("/stream")
async def stream_video(
    url: str = Query(...),
    quality: str = Query("720p"),
    type: str = Query("video")
):
    """
    Download video/audio using yt-dlp and stream it to the client.
    The Android app downloads this stream directly.
    """
    try:
        # Create temp directory for download
        tmp_dir = tempfile.mkdtemp()

        if type == "video":
            fmt = QUALITY_FORMAT_MAP.get(quality, QUALITY_FORMAT_MAP["720p"])
            ext = "mp4"
            output_template = os.path.join(tmp_dir, "video.%(ext)s")
        else:
            # Audio only
            audio_fmt = type if type in ["mp3", "m4a"] else "mp3"
            fmt = "bestaudio/best"
            ext = audio_fmt
            output_template = os.path.join(tmp_dir, f"audio.%(ext)s")

        opts = {
            **BASE_YDL_OPTS,
            "format": fmt,
            "outtmpl": output_template,
            "merge_output_format": ext if type == "video" else None,
        }

        if type != "video":
            opts["postprocessors"] = [{
                "key": "FFmpegExtractAudio",
                "preferredcodec": ext,
                "preferredquality": "192",
            }]

        loop = asyncio.get_event_loop()

        def download():
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=True)
                return info.get("title", "video")

        title = await loop.run_in_executor(None, download)

        # Find the downloaded file
        downloaded_file = None
        for f in os.listdir(tmp_dir):
            if f.endswith(f".{ext}"):
                downloaded_file = os.path.join(tmp_dir, f)
                break

        # Fallback: find any file
        if not downloaded_file:
            files = os.listdir(tmp_dir)
            if files:
                downloaded_file = os.path.join(tmp_dir, files[0])

        if not downloaded_file or not os.path.exists(downloaded_file):
            raise HTTPException(status_code=404, detail="Download failed - file not found")

        file_size = os.path.getsize(downloaded_file)

        # Sanitize title for filename
        safe_title = "".join(c for c in title if c.isalnum() or c in " -_")[:50]
        filename = f"{safe_title}.{ext}"

        # Stream the file to client
        def iterfile():
            with open(downloaded_file, "rb") as f:
                while chunk := f.read(1024 * 1024):  # 1MB chunks
                    yield chunk
            # Cleanup temp file after streaming
            try:
                os.remove(downloaded_file)
                os.rmdir(tmp_dir)
            except:
                pass

        media_type = "video/mp4" if type == "video" else f"audio/{ext}"

        return StreamingResponse(
            iterfile(),
            media_type=media_type,
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Content-Length": str(file_size),
                "Accept-Ranges": "bytes",
            }
        )

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Download failed: {str(e)}")


# ─── Direct URL (for info only) ───────────────────────────────────────────────

@app.get("/download")
async def get_download_url(
    id: str = Query(...),
    quality: str = Query("720p"),
    format: str = Query("mp4")
):
    """Get info about a YouTube video by ID."""
    youtube_url = f"https://www.youtube.com/watch?v={id}"
    base_url = os.environ.get("RAILWAY_PUBLIC_DOMAIN", "")
    if base_url:
        base_url = f"https://{base_url}"

    return {
        "success": True,
        "url": f"{base_url}/stream?url={quote(youtube_url)}&quality={quality}&type={'video' if format == 'mp4' else format}",
        "ext": format
    }


if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("PORT", 8000))
    uvicorn.run("main:app", host="0.0.0.0", port=port, reload=False)
