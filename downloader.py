from __future__ import annotations

import asyncio
import logging
import re
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any, List, Optional
from urllib.parse import urlparse

import yt_dlp

from config import Config
from media_utils import MediaBundle, MediaFile

if TYPE_CHECKING:
    from storage import StateStorage

logger = logging.getLogger(__name__)

URL_REGEX = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".m4v"}


def extract_urls(text: str) -> List[str]:
    if not text:
        return []
    urls = URL_REGEX.findall(text)
    cleaned: List[str] = []
    for u in urls:
        cleaned.append(u.rstrip(").,;!?"))
    return cleaned


def classify_url(url: str) -> Optional[str]:
    """Определяет тип ссылки: instagram | youtube_shorts | youtube_video | None."""
    try:
        parsed = urlparse(url)
    except Exception:
        return None

    host = (parsed.netloc or "").lower()
    path = (parsed.path or "").lower()

    if any(d in host for d in ("instagram.com", "instagr.am")):
        if any(seg in path for seg in ("/reel/", "/reels/", "/p/", "/tv/", "/stories/")):
            return "instagram"
        return None

    if any(d in host for d in ("youtube.com", "youtu.be")):
        if "/shorts/" in path:
            return "youtube_shorts"
        if "youtu.be" in host or "/watch" in path or "/live/" in path:
            return "youtube_video"
        return None

    return None


class MediaDownloader:
    """Скачивает медиа по ссылкам (YouTube Shorts/Video + Instagram Reels/Фото/Альбомы)."""

    def __init__(self, cfg: Config, storage: "StateStorage | None" = None, ig_client: Any = None) -> None:
        self.cfg = cfg
        self.storage = storage
        self.ig_client = ig_client

    def set_ig_client(self, ig_client: Any) -> None:
        self.ig_client = ig_client

    def is_url_allowed(self, url: str) -> tuple[bool, Optional[str]]:
        kind = classify_url(url)
        en_ig = (
            self.storage.get_setting("link_enable_instagram", self.cfg.link_enable_instagram)
            if self.storage
            else self.cfg.link_enable_instagram
        )
        en_shorts = (
            self.storage.get_setting("link_enable_yt_shorts", self.cfg.link_enable_yt_shorts)
            if self.storage
            else self.cfg.link_enable_yt_shorts
        )
        en_yt = (
            self.storage.get_setting("link_enable_yt_video", self.cfg.link_enable_yt_video)
            if self.storage
            else self.cfg.link_enable_yt_video
        )

        if kind == "instagram" and en_ig:
            return True, kind
        if kind == "youtube_shorts" and en_shorts:
            return True, kind
        if kind == "youtube_video" and en_yt:
            return True, kind
        return False, kind

    async def download_from_url(self, url: str, sender: str = "") -> MediaBundle:
        allowed, kind = self.is_url_allowed(url)
        if not allowed or kind is None:
            raise ValueError(f"Ссылка отключена в настройках или не поддерживается: {url}")

        work_dir = self.cfg.temp_dir / f"dl_{uuid.uuid4().hex[:10]}"
        work_dir.mkdir(parents=True, exist_ok=True)

        bundle = MediaBundle(
            sender=sender,
            source_url=url,
            source_label="Telegram Channel Link",
            work_dir=work_dir,
        )

        if kind == "instagram" and self.ig_client is not None:
            try:
                files = await asyncio.to_thread(self._download_ig_via_client, url, work_dir)
                if files:
                    bundle.files = files
                    return bundle
            except Exception as exc:
                logger.warning(
                    "instagrapi не смог скачать %s (%s), переключаюсь на yt-dlp",
                    url,
                    exc,
                )

        files = await asyncio.to_thread(self._download_via_ytdlp, url, work_dir)
        bundle.files = files
        return bundle

    def _download_ig_via_client(self, url: str, work_dir: Path) -> List[MediaFile]:
        media_pk = self.ig_client.media_pk_from_url(url)
        media = self.ig_client.media_info(media_pk)
        return download_instagrapi_media(self.ig_client, media, work_dir)

    def _download_via_ytdlp(self, url: str, work_dir: Path) -> List[MediaFile]:
        max_h = (
            int(self.storage.get_setting("ytdlp_max_height", self.cfg.ytdlp_max_height))
            if self.storage
            else self.cfg.ytdlp_max_height
        )
        fmt = "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best"
        if max_h > 0:
            fmt = (
                f"bestvideo[height<={max_h}][ext=mp4]+bestaudio[ext=m4a]/"
                f"best[height<={max_h}][ext=mp4]/best[height<={max_h}]/best"
            )

        ydl_opts: dict[str, Any] = {
            "outtmpl": str(work_dir / "%(id)s.%(ext)s"),
            "format": fmt,
            "merge_output_format": "mp4",
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "retries": 3,
        }
        if self.cfg.ytdlp_cookies_file and Path(self.cfg.ytdlp_cookies_file).exists():
            ydl_opts["cookiefile"] = self.cfg.ytdlp_cookies_file

        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            ydl.extract_info(url, download=True)

        files: List[MediaFile] = []
        for path in sorted(work_dir.iterdir()):
            if not path.is_file():
                continue
            ext = path.suffix.lower()
            if ext in VIDEO_EXTS:
                files.append(MediaFile(path=path, kind="video"))
            elif ext in IMAGE_EXTS:
                files.append(MediaFile(path=path, kind="photo"))
        return files


def download_instagrapi_media(ig_client: Any, media: Any, work_dir: Path) -> List[MediaFile]:
    """Скачивает одиночное фото/видео/рилс или альбом (карусель) через instagrapi."""
    files: List[MediaFile] = []
    media_type = getattr(media, "media_type", None)

    if media_type == 1:
        downloaded = Path(ig_client.photo_download(media.pk, folder=work_dir))
        files.append(MediaFile(path=downloaded, kind="photo"))
    elif media_type == 2:
        downloaded = Path(ig_client.video_download(media.pk, folder=work_dir))
        files.append(MediaFile(path=downloaded, kind="video"))
    elif media_type == 8:
        paths = ig_client.album_download(media.pk, folder=work_dir)
        for p in paths:
            path = Path(p)
            ext = path.suffix.lower()
            kind = "video" if ext in VIDEO_EXTS else "photo"
            files.append(MediaFile(path=path, kind=kind))
    return files
