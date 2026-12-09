from __future__ import annotations

import asyncio
import logging
import random
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional
from urllib.parse import unquote

from instagrapi import Client
from instagrapi.exceptions import (
    ChallengeRequired,
    LoginRequired,
    PleaseWaitFewMinutes,
    RateLimitError,
)

from config import Config
from downloader import download_instagrapi_media, extract_urls
from media_utils import MediaBundle, MediaFile
from storage import StateStorage

logger = logging.getLogger(__name__)

SendCallback = Callable[[MediaBundle], Awaitable[None]]


class InstagramDirectPoller:
    """
    Адаптивный мониторинг Instagram Direct через instagrapi.
    Читает живые настройки из админки (пауза, типы контента, интервалы опроса) без перезапуска.
    """

    def __init__(
        self,
        cfg: Config,
        storage: StateStorage,
        on_media: SendCallback,
    ) -> None:
        self.cfg = cfg
        self.storage = storage
        self.on_media = on_media
        self.client = Client()
        self.current_interval: float = float(cfg.ig_poll_min_seconds)
        self._user_cache: Dict[int, str] = {}
        self._self_user_id: Optional[int] = None
        self._stop_event = asyncio.Event()

    def stop(self) -> None:
        self._stop_event.set()

    def login_sync(self) -> None:
        if not self.cfg.ig_session_id and (not self.cfg.ig_username or not self.cfg.ig_password):
            raise ValueError(
                "Для IG_MODE=instagrapi укажите IG_SESSION_ID (рекомендуется) "
                "либо IG_USERNAME и IG_PASSWORD в .env"
            )

        if self.cfg.ig_proxy:
            self.client.set_proxy(self.cfg.ig_proxy)
            logger.info("Instagram-клиент использует прокси.")

        self.client.delay_range = [1, 3]

        session_path = self.cfg.ig_session_file
        logged_in = False

        if self.cfg.ig_session_id:
            clean_sid = unquote(self.cfg.ig_session_id.strip().strip('"').strip("'"))
            self.client.login_by_sessionid(clean_sid)
            self.client.dump_settings(str(session_path))
            logged_in = True
            logger.info("Вход в Instagram по IG_SESSION_ID выполнен успешно.")

        if not logged_in and session_path.exists():
            try:
                self.client.load_settings(str(session_path))
                self.client.login(self.cfg.ig_username, self.cfg.ig_password)
                self.client.get_timeline_feed()
                logged_in = True
                logger.info("Сессия Instagram успешно восстановлена из %s", session_path)
            except LoginRequired:
                logger.warning("Сохранённая сессия истекла — выполняю повторный вход.")
                old_settings = self.client.get_settings()
                self.client.set_settings({})
                if "uuids" in old_settings:
                    self.client.set_uuids(old_settings["uuids"])
            except Exception as exc:
                logger.warning("Не удалось восстановить сессию (%s), вхожу заново.", exc)

        if not logged_in:
            try:
                self.client.login(self.cfg.ig_username, self.cfg.ig_password)
                self.client.dump_settings(str(session_path))
                logger.info("Выполнен вход в Instagram, сессия сохранена в %s", session_path)
            except TypeError as exc:
                if "NoneType" in str(exc):
                    raise RuntimeError(
                        "Instagram не вернул ключ шифрования пароля при launcher/sync. "
                        "Укажите IG_SESSION_ID из cookies браузера в .env — см. README.md."
                    ) from exc
                raise

        if self.client.user_id is not None:
            self._self_user_id = int(self.client.user_id)

    async def run(self) -> None:
        await asyncio.to_thread(self.login_sync)

        if self.cfg.ig_ignore_old_on_start and not self.storage.get_meta("ig_seeded"):
            logger.info("Первичный запуск: фиксирую текущие сообщения Direct без отправки в канал...")
            await asyncio.to_thread(self._seed_existing_messages_sync)
            self.storage.set_meta("ig_seeded", "1")
            logger.info("Базовое состояние Direct зафиксировано. Жду новые сообщения.")

        while not self._stop_event.is_set():
            poll_min = float(self.storage.get_setting("ig_poll_min_seconds", self.cfg.ig_poll_min_seconds))
            poll_max = float(self.storage.get_setting("ig_poll_max_seconds", self.cfg.ig_poll_max_seconds))

            if bool(self.storage.get_setting("ig_paused", False)):
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=5.0)
                except asyncio.TimeoutError:
                    pass
                continue

            found_new = False
            try:
                bundles = await asyncio.to_thread(self._poll_once_sync)
                for item_id, sender, media_url, bundle in bundles:
                    found_new = True
                    try:
                        await self.on_media(bundle)
                        self.storage.mark_processed(
                            item_id=item_id,
                            source="ig_direct",
                            sender=sender,
                            media_url=media_url,
                        )
                    except Exception as send_exc:
                        logger.exception("Ошибка отправки в Telegram (item_id=%s): %s", item_id, send_exc)
                    finally:
                        bundle.cleanup()

                if found_new:
                    self.current_interval = poll_min
                else:
                    self.current_interval = min(poll_max, max(poll_min, self.current_interval * 1.25))

            except (PleaseWaitFewMinutes, RateLimitError) as rl_exc:
                backoff = max(180.0, poll_max * 3)
                logger.warning(
                    "Instagram ограничил частоту запросов (%s). Пауза %.0f сек.",
                    rl_exc,
                    backoff,
                )
                self.current_interval = backoff
            except ChallengeRequired:
                logger.error(
                    "Instagram запросил подтверждение (ChallengeRequired). "
                    "Пройдите проверку на аккаунте или обновите IG_SESSION_ID. Пауза 300 сек."
                )
                self.current_interval = 300.0
            except LoginRequired:
                logger.warning("Сессия Instagram сброшена, пробую перелогиниться...")
                try:
                    await asyncio.to_thread(self.login_sync)
                except Exception as login_exc:
                    logger.error("Повторный вход не удался: %s", login_exc)
                    self.current_interval = 120.0
            except Exception as exc:
                logger.exception("Ошибка при опросе Direct: %s", exc)
                self.current_interval = min(poll_max, self.current_interval + 15)

            jitter = random.uniform(-self.cfg.ig_poll_jitter_seconds, self.cfg.ig_poll_jitter_seconds)
            sleep_for = max(5.0, self.current_interval + jitter)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=sleep_for)
            except asyncio.TimeoutError:
                pass

    def _seed_existing_messages_sync(self) -> None:
        threads = self.client.direct_threads(amount=self.cfg.ig_poll_threads_limit)
        for thread in threads:
            for msg in getattr(thread, "messages", []) or []:
                item_id = str(getattr(msg, "id", ""))
                if item_id:
                    self.storage.mark_processed(item_id=item_id, source="ig_seed")

    def _resolve_sender(self, thread: Any, user_id: Any) -> str:
        if user_id is None:
            return "unknown"
        uid = int(user_id)
        if uid in self._user_cache:
            return self._user_cache[uid]

        for u in getattr(thread, "users", []) or []:
            if int(getattr(u, "pk", 0)) == uid:
                uname = f"@{u.username}" if getattr(u, "username", None) else str(uid)
                self._user_cache[uid] = uname
                return uname

        try:
            uinfo = self.client.user_info(uid)
            uname = f"@{uinfo.username}" if getattr(uinfo, "username", None) else str(uid)
            self._user_cache[uid] = uname
            return uname
        except Exception:
            return f"id:{uid}"

    def _poll_once_sync(self) -> List[tuple[str, str, str, MediaBundle]]:
        results: List[tuple[str, str, str, MediaBundle]] = []
        threads = self.client.direct_threads(amount=self.cfg.ig_poll_threads_limit)

        for thread in threads:
            messages = list(getattr(thread, "messages", []) or [])
            messages.reverse()

            for msg in messages:
                item_id = str(getattr(msg, "id", ""))
                if not item_id or self.storage.is_processed(item_id):
                    continue

                sender_id = getattr(msg, "user_id", None)
                if self._self_user_id and sender_id and int(sender_id) == self._self_user_id:
                    self.storage.mark_processed(item_id=item_id, source="ig_self")
                    continue

                sender = self._resolve_sender(thread, sender_id)
                bundle = self._extract_bundle_from_message_sync(msg, sender)
                if bundle and bundle.files:
                    results.append((item_id, sender, bundle.source_url, bundle))
                else:
                    self.storage.mark_processed(item_id=item_id, source="ig_skipped", sender=sender)

        return results

    def _is_media_type_enabled(self, media_type: Optional[int]) -> bool:
        if media_type == 1:
            return bool(self.storage.get_setting("ig_download_photos", self.cfg.ig_download_photos))
        if media_type == 2:
            return bool(self.storage.get_setting("ig_download_reels", self.cfg.ig_download_reels))
        if media_type == 8:
            return bool(self.storage.get_setting("ig_download_albums", self.cfg.ig_download_albums))
        return True

    def _extract_bundle_from_message_sync(self, msg: Any, sender: str) -> Optional[MediaBundle]:
        work_dir = self.cfg.temp_dir / f"dm_{uuid.uuid4().hex[:10]}"
        work_dir.mkdir(parents=True, exist_ok=True)

        item_type = str(getattr(msg, "item_type", "") or "").lower()
        source_url = ""
        files: List[MediaFile] = []

        try:
            shared_media = getattr(msg, "clip", None) or getattr(msg, "media_share", None)
            if shared_media is not None:
                m_type = getattr(shared_media, "media_type", None)
                if not self._is_media_type_enabled(m_type):
                    return None
                code = getattr(shared_media, "code", None)
                if code:
                    prefix = "reel" if m_type == 2 else "p"
                    source_url = f"https://www.instagram.com/{prefix}/{code}/"
                pk = getattr(shared_media, "pk", None)
                if pk:
                    full_media = self.client.media_info(pk)
                    files = download_instagrapi_media(self.client, full_media, work_dir)

            if not files and ("xma" in item_type or getattr(msg, "xma_share", None) is not None):
                xma = getattr(msg, "xma_share", None)
                target_url = str(getattr(xma, "video_url", "") or getattr(xma, "target_url", "") or "")
                if not target_url and getattr(msg, "text", None):
                    urls = extract_urls(msg.text)
                    target_url = urls[0] if urls else ""
                if target_url and "instagram.com" in target_url:
                    source_url = target_url
                    pk = self.client.media_pk_from_url(target_url)
                    full_media = self.client.media_info(pk)
                    if not self._is_media_type_enabled(getattr(full_media, "media_type", None)):
                        return None
                    files = download_instagrapi_media(self.client, full_media, work_dir)

            if not files and getattr(msg, "media", None) is not None:
                direct_media = msg.media
                m_type = getattr(direct_media, "media_type", None)
                if not self._is_media_type_enabled(m_type):
                    return None
                video_url = getattr(direct_media, "video_url", None)
                thumb_url = getattr(direct_media, "thumbnail_url", None)
                if video_url:
                    source_url = str(video_url)
                    out_file = work_dir / "direct_video.mp4"
                    urllib.request.urlretrieve(str(video_url), out_file)
                    files.append(MediaFile(path=out_file, kind="video"))
                elif thumb_url:
                    source_url = str(thumb_url)
                    out_file = work_dir / "direct_photo.jpg"
                    urllib.request.urlretrieve(str(thumb_url), out_file)
                    files.append(MediaFile(path=out_file, kind="photo"))

            if not files and getattr(msg, "text", None):
                for u in extract_urls(msg.text):
                    if "instagram.com" in u or "instagr.am" in u:
                        source_url = u
                        pk = self.client.media_pk_from_url(u)
                        full_media = self.client.media_info(pk)
                        if not self._is_media_type_enabled(getattr(full_media, "media_type", None)):
                            return None
                        files = download_instagrapi_media(self.client, full_media, work_dir)
                        break

        except Exception as exc:
            logger.warning("Не удалось скачать медиа из Direct (type=%s): %s", item_type, exc)

        if not files:
            MediaBundle(work_dir=work_dir).cleanup()
            return None

        return MediaBundle(
            files=files,
            sender=sender,
            source_url=source_url,
            source_label="Instagram Direct",
            work_dir=work_dir,
        )
