from __future__ import annotations

import asyncio
import html
import logging
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, List, Literal
from urllib.parse import urlparse

from config import Config

if TYPE_CHECKING:
    from storage import StateStorage

logger = logging.getLogger(__name__)

MediaKind = Literal["video", "photo"]


@dataclass
class MediaFile:
    path: Path
    kind: MediaKind
    size_bytes: int = 0

    def __post_init__(self) -> None:
        if self.size_bytes <= 0 and self.path.exists():
            self.size_bytes = self.path.stat().st_size


@dataclass
class MediaBundle:
    files: List[MediaFile] = field(default_factory=list)
    sender: str = ""
    source_url: str = ""
    source_label: str = "Instagram Direct"
    work_dir: Path | None = None

    @property
    def total_size_bytes(self) -> int:
        return sum(f.size_bytes for f in self.files)

    def cleanup(self) -> None:
        if self.work_dir and self.work_dir.exists():
            shutil.rmtree(self.work_dir, ignore_errors=True)


def format_size(size_bytes: int) -> str:
    if size_bytes < 1024:
        return f"{size_bytes} Б"
    kb = size_bytes / 1024
    if kb < 1024:
        return f"{kb:.1f} КБ"
    mb = kb / 1024
    if mb < 1024:
        return f"{mb:.2f} МБ"
    gb = mb / 1024
    return f"{gb:.2f} ГБ"


def get_platform_label(url: str) -> str:
    """Возвращает короткое красивое название соцсети вместо сырого URL."""
    if not url:
        return "Источник"
    try:
        host = (urlparse(url).netloc or "").lower()
    except Exception:
        return "Источник"

    if host.startswith("www."):
        host = host[4:]

    mapping = (
        (("youtube.com", "youtu.be", "m.youtube.com"), "YouTube"),
        (("instagram.com", "instagr.am", "cdninstagram.com"), "Instagram"),
        (("tiktok.com", "vm.tiktok.com", "vt.tiktok.com"), "TikTok"),
        (("vk.com", "vkvideo.ru", "m.vk.com"), "VK"),
        (("t.me", "telegram.me"), "Telegram"),
        (("x.com", "twitter.com"), "X"),
        (("facebook.com", "fb.watch"), "Facebook"),
        (("vimeo.com",), "Vimeo"),
        (("twitch.tv",), "Twitch"),
        (("pinterest.com", "pin.it"), "Pinterest"),
        (("reddit.com", "redd.it"), "Reddit"),
    )
    for domains, label in mapping:
        if any(host == d or host.endswith("." + d) for d in domains):
            return label

    if host:
        name = host.split(".")[0]
        return name.capitalize() if name else "Источник"
    return "Источник"


def build_caption(
    cfg: Config,
    bundle: MediaBundle,
    storage: "StateStorage | None" = None,
    extra_note: str = "",
) -> str:
    show_sender = storage.get_setting("log_show_sender", cfg.log_show_sender) if storage else cfg.log_show_sender
    show_link = storage.get_setting("log_show_link", cfg.log_show_link) if storage else cfg.log_show_link
    show_size = storage.get_setting("log_show_size", cfg.log_show_size) if storage else cfg.log_show_size

    lines: List[str] = []

    if show_sender and bundle.sender:
        lines.append(f"<b>Отправитель:</b> {html.escape(bundle.sender)}")

    if show_link and bundle.source_url:
        safe_url = html.escape(bundle.source_url, quote=True)
        label = html.escape(get_platform_label(bundle.source_url))
        lines.append(f'<b>Ссылка:</b> <a href="{safe_url}">{label}</a>')

    if show_size and bundle.files:
        total = bundle.total_size_bytes
        if len(bundle.files) > 1:
            lines.append(
                f"<b>Вес:</b> {format_size(total)} (файлов: {len(bundle.files)})"
            )
        else:
            lines.append(f"<b>Вес:</b> {format_size(total)}")

    if extra_note:
        lines.append(f"<i>{html.escape(extra_note)}</i>")

    caption = "\n".join(lines)
    if len(caption) > 1000:
        caption = caption[:997] + "..."
    return caption


def _probe_duration_seconds(video_path: Path) -> float:
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        str(video_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    try:
        return max(1.0, float(res.stdout.strip()))
    except (ValueError, TypeError):
        return 60.0


def _compress_video_sync(input_path: Path, target_mb: int) -> Path | None:
    if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
        logger.warning("ffmpeg/ffprobe не найдены в PATH — сжатие невозможно.")
        return None

    duration = _probe_duration_seconds(input_path)
    target_bits = target_mb * 8 * 1024 * 1024 * 0.90
    audio_kbps = 96
    video_kbps = max(250, int((target_bits / duration) / 1000) - audio_kbps)

    output_path = input_path.with_name(f"{input_path.stem}_compressed.mp4")
    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(input_path),
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-b:v",
        f"{video_kbps}k",
        "-maxrate",
        f"{int(video_kbps * 1.2)}k",
        "-bufsize",
        f"{int(video_kbps * 2)}k",
        "-vf",
        "scale='min(1280,iw)':-2",
        "-c:a",
        "aac",
        "-b:a",
        f"{audio_kbps}k",
        "-movflags",
        "+faststart",
        str(output_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if res.returncode != 0 or not output_path.exists():
        logger.error("Ошибка ffmpeg: %s", res.stderr[-500:])
        return None
    return output_path


async def compress_video_to_target(input_path: Path, target_mb: int) -> Path | None:
    return await asyncio.to_thread(_compress_video_sync, input_path, target_mb)
