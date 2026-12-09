from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Set

from dotenv import load_dotenv


def _env_bool(name: str, default: bool) -> bool:
    val = os.getenv(name)
    if val is None or val.strip() == "":
        return default
    return val.strip().lower() in {"1", "true", "yes", "y", "on"}


def _env_int(name: str, default: int) -> int:
    val = os.getenv(name)
    if val is None or val.strip() == "":
        return default
    return int(val.strip())


def _env_int_set(name: str) -> Set[int]:
    raw = os.getenv(name, "").strip()
    if not raw:
        return set()
    result: Set[int] = set()
    for part in raw.split(","):
        part = part.strip()
        if part:
            result.add(int(part))
    return result


@dataclass
class Config:
    # Telegram
    tg_bot_token: str
    tg_channel_id: int
    tg_admin_ids: Set[int] = field(default_factory=set)
    tg_local_bot_api_url: str = ""
    tg_large_file_mode: str = "compress"  # compress | local_api | link_only
    tg_max_file_size_mb: int = 49

    # Instagram mode: instagrapi | webhook | disabled
    ig_mode: str = "instagrapi"
    ig_username: str = ""
    ig_password: str = ""
    ig_session_id: str = ""
    ig_proxy: str = ""
    ig_session_file: Path = Path("data/ig_session.json")
    ig_ignore_old_on_start: bool = True

    # Direct polling (adaptive backoff + jitter to avoid rate limits)
    ig_poll_min_seconds: int = 15
    ig_poll_max_seconds: int = 60
    ig_poll_jitter_seconds: int = 4
    ig_poll_threads_limit: int = 15

    # Selective Direct content filters
    ig_download_reels: bool = True
    ig_download_photos: bool = True
    ig_download_albums: bool = True

    # Official Instagram Webhook (optional, for future VPS + Business account)
    ig_webhook_host: str = "0.0.0.0"
    ig_webhook_port: int = 8080
    ig_webhook_verify_token: str = ""
    ig_app_secret: str = ""
    ig_access_token: str = ""

    # Selective channel link downloader filters
    link_enable_instagram: bool = True
    link_enable_yt_shorts: bool = True
    link_enable_yt_video: bool = True
    ytdlp_max_height: int = 1080  # 0 = best available
    ytdlp_cookies_file: str = ""

    # Telegram log caption options
    log_show_sender: bool = True
    log_show_link: bool = True
    log_show_size: bool = True

    # Storage & temp files
    db_path: Path = Path("data/bot_state.db")
    temp_dir: Path = Path("data/tmp")

    @classmethod
    def load(cls, env_path: str | Path | None = None) -> "Config":
        load_dotenv(dotenv_path=env_path)

        bot_token = os.getenv("TG_BOT_TOKEN", "").strip()
        channel_raw = os.getenv("TG_CHANNEL_ID", "").strip()
        if not bot_token:
            raise ValueError("TG_BOT_TOKEN не задан в .env")
        if not channel_raw:
            raise ValueError("TG_CHANNEL_ID не задан в .env")

        large_mode = os.getenv("TG_LARGE_FILE_MODE", "compress").strip().lower()
        if large_mode not in {"compress", "local_api", "link_only"}:
            raise ValueError("TG_LARGE_FILE_MODE должен быть: compress, local_api или link_only")

        ig_mode = os.getenv("IG_MODE", "instagrapi").strip().lower()
        if ig_mode not in {"instagrapi", "webhook", "disabled"}:
            raise ValueError("IG_MODE должен быть: instagrapi, webhook или disabled")

        local_api = os.getenv("TG_LOCAL_BOT_API_URL", "").strip().rstrip("/")
        default_max_mb = 1950 if (large_mode == "local_api" and local_api) else 49

        cfg = cls(
            tg_bot_token=bot_token,
            tg_channel_id=int(channel_raw),
            tg_admin_ids=_env_int_set("TG_ADMIN_IDS"),
            tg_local_bot_api_url=local_api,
            tg_large_file_mode=large_mode,
            tg_max_file_size_mb=_env_int("TG_MAX_FILE_SIZE_MB", default_max_mb),
            ig_mode=ig_mode,
            ig_username=os.getenv("IG_USERNAME", "").strip(),
            ig_password=os.getenv("IG_PASSWORD", "").strip(),
            ig_session_id=os.getenv("IG_SESSION_ID", "").strip(),
            ig_proxy=os.getenv("IG_PROXY", "").strip(),
            ig_session_file=Path(os.getenv("IG_SESSION_FILE", "data/ig_session.json")),
            ig_ignore_old_on_start=_env_bool("IG_IGNORE_OLD_ON_START", True),
            ig_poll_min_seconds=max(5, _env_int("IG_POLL_MIN_SECONDS", 15)),
            ig_poll_max_seconds=max(15, _env_int("IG_POLL_MAX_SECONDS", 60)),
            ig_poll_jitter_seconds=max(0, _env_int("IG_POLL_JITTER_SECONDS", 4)),
            ig_poll_threads_limit=max(1, _env_int("IG_POLL_THREADS_LIMIT", 15)),
            ig_download_reels=_env_bool("IG_DOWNLOAD_REELS", True),
            ig_download_photos=_env_bool("IG_DOWNLOAD_PHOTOS", True),
            ig_download_albums=_env_bool("IG_DOWNLOAD_ALBUMS", True),
            ig_webhook_host=os.getenv("IG_WEBHOOK_HOST", "0.0.0.0").strip(),
            ig_webhook_port=_env_int("IG_WEBHOOK_PORT", 8080),
            ig_webhook_verify_token=os.getenv("IG_WEBHOOK_VERIFY_TOKEN", "").strip(),
            ig_app_secret=os.getenv("IG_APP_SECRET", "").strip(),
            ig_access_token=os.getenv("IG_ACCESS_TOKEN", "").strip(),
            link_enable_instagram=_env_bool("LINK_ENABLE_INSTAGRAM", True),
            link_enable_yt_shorts=_env_bool("LINK_ENABLE_YT_SHORTS", True),
            link_enable_yt_video=_env_bool("LINK_ENABLE_YT_VIDEO", True),
            ytdlp_max_height=max(0, _env_int("YTDLP_MAX_HEIGHT", 1080)),
            ytdlp_cookies_file=os.getenv("YTDLP_COOKIES_FILE", "").strip(),
            log_show_sender=_env_bool("LOG_SHOW_SENDER", True),
            log_show_link=_env_bool("LOG_SHOW_LINK", True),
            log_show_size=_env_bool("LOG_SHOW_SIZE", True),
            db_path=Path(os.getenv("DB_PATH", "data/bot_state.db")),
            temp_dir=Path(os.getenv("TEMP_DIR", "data/tmp")),
        )

        if cfg.ig_poll_max_seconds < cfg.ig_poll_min_seconds:
            cfg.ig_poll_max_seconds = cfg.ig_poll_min_seconds

        if cfg.ig_mode == "webhook":
            if not cfg.ig_webhook_verify_token:
                raise ValueError("IG_WEBHOOK_VERIFY_TOKEN обязателен при IG_MODE=webhook")
            if not cfg.ig_app_secret:
                raise ValueError(
                    "IG_APP_SECRET обязателен при IG_MODE=webhook: "
                    "им проверяется заголовок X-Hub-Signature-256"
                )

        cfg.db_path.parent.mkdir(parents=True, exist_ok=True)
        cfg.temp_dir.mkdir(parents=True, exist_ok=True)
        cfg.ig_session_file.parent.mkdir(parents=True, exist_ok=True)
        return cfg

