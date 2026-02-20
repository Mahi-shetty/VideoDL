"""
VideoDownloader Backend API v3
================================
Fast approach: proxy stream through server with proper headers.
"""

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
import yt_dlp
import asyncio
import os
import httpx
from urllib.parse import quote

app = FastAPI(title="VideoDownloader API", version="3.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

def get_ydl_opts(fmt="best"):
    return {
        "quiet": True,
        "no_warnings": True,
        "format": fmt,
        "socket_timeout": 30,
        "nocheckcertificate": True,
        "geo_bypass": True,
        "http_headers": {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        }
    }

@app.get("/health")
async def health():
    return {"status": "ok", "version": "3.0.0"}


@app.get("/info")
async def get_video_info(url: str = Query(...)):
    try:
        loop = asyncio.get_event_loop()

        def extract():
            with yt_dlp.YoutubeDL(get_ydl_opts()) as ydl:
                return ydl.extract_info(url, download=False)

        info = await loop.run_in_executor(None, extract)
        if not info:
            raise HTTPException(status_code=404, detail="Could not extract video info")

        base = os.environ.get("RAILWAY_PUBLIC_DOMAIN", "")
        base_url = f"https://{base}" if base else ""

        formats = []
        seen_heights = set()

        for f in info.get("formats", []):
            height = f.get("height", 0) or 0
            vcodec = f.get("vcodec", "none")
            acodec = f.get("acodec", "none")

            if not f.get("url"):
                continue

            if vcodec != "none" and height > 0 and height not in seen_heights:
                seen_heights.add(height)
                formats.append({
                    "format_id": f"video_{height}p",
                    "quality": f"{height}p",
                    "ext": "mp4",
                    "filesize": f.get("filesize") or 0,
                    "vcodec": vcodec,
                    "acodec": acodec,
                    "vbr": f.get("vbr", 0) or 0,
                    "abr": f.get("abr", 0) or 0,
                    "url": f"{base_url}/proxy?url={quote(url)}&quality={height}p",
                    "height": height
                })

        # Add audio
        formats.append({
            "format_id": "audio_mp3",
            "quality": "Audio Only (MP3)",
            "ext": "mp3",
            "filesize": 0,
            "vcodec": "none",
            "acodec": "mp3",
            "vbr": 0,
            "abr": 128,
            "url": f"{base_url}/proxy?url={quote(url)}&quality=audio&type=mp3",
            "height": 0
        })

        formats = sorted(
            [f for f in formats if f.get("height", 0) > 0],
            key=lambda x: x.get("height", 0),
            reverse=True
        ) + [f for f in formats if f.get("height", 0) == 0]

        return {
            "success": True,
            "data": {
                "id": info.get("id", ""),
                "title": info.get("title", ""),
                "description": (info.get("description") or "")[:300],
                "thumbnail": info.get("thumbnail", ""),
                "duration": info.get("duration", 0),
                "uploader": info.get("uploader") or info.get("channel", ""),
                "formats": formats
            }
        }

    except yt_dlp.utils.DownloadError as e:
        raise HTTPException(status_code=422, detail=str(e)[:200])
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)[:200])


@app.get("/proxy")
async def proxy_download(
    url: str = Query(...),
    quality: str = Query("720p"),
    type: str = Query("video")
):
    try:
        loop = asyncio.get_event_loop()

        if type == "mp3" or quality == "audio":
            fmt = "bestaudio[ext=m4a]/bestaudio/best"
        else:
            height = quality.replace("p", "")
            fmt = f"bestvideo[height<={height}][ext=mp4]+bestaudio[ext=m4a]/best[height<={height}]/best"

        def get_url():
            with yt_dlp.YoutubeDL(get_ydl_opts(fmt)) as ydl:
                info = ydl.extract_info(url, download=False)
                title = info.get("title", "video")
                requested = info.get("requested_formats") or []
                if requested:
                    direct_url = requested[0].get("url", "")
                else:
                    direct_url = info.get("url", "")
                http_headers = info.get("http_headers", {})
                return direct_url, title, http_headers

        direct_url, title, ydl_headers = await loop.run_in_executor(None, get_url)

        if not direct_url:
            raise HTTPException(status_code=404, detail="Could not get download URL")

        safe_title = "".join(c for c in title if c.isalnum() or c in " -_")[:60].strip()
        ext = "mp3" if type == "mp3" else "mp4"
        filename = f"{safe_title}.{ext}"

        req_headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Referer": "https://www.youtube.com/",
            "Origin": "https://www.youtube.com",
        }
        req_headers.update(ydl_headers)

        async def stream():
            async with httpx.AsyncClient(timeout=300, follow_redirects=True) as client:
                async with client.stream("GET", direct_url, headers=req_headers) as response:
                    async for chunk in response.aiter_bytes(chunk_size=512 * 1024):
                        yield chunk

        media_type = "audio/mpeg" if ext == "mp3" else "video/mp4"

        return StreamingResponse(
            stream(),
            media_type=media_type,
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
            }
        )

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Proxy failed: {str(e)[:200]}")


if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("PORT", 8000))
    uvicorn.run("main:app", host="0.0.0.0", port=port, reload=False)
    
