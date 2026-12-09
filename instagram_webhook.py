from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import json
import logging
import socket
import uuid
from pathlib import Path
from typing import Awaitable, Callable
from urllib.parse import urljoin, urlparse

import aiohttp
from aiohttp import web

from config import Config
from media_utils import MediaBundle, MediaFile
from storage import StateStorage

logger = logging.getLogger(__name__)

SendCallback = Callable[[MediaBundle], Awaitable[None]]

_SIGNATURE_HEADER = "X-Hub-Signature-256"
_SIGNATURE_PREFIX = "sha256="
_MAX_BODY_BYTES = 1024 * 1024
_MAX_MEDIA_BYTES = 200 * 1024 * 1024
_MAX_REDIRECTS = 3
_CHUNK_BYTES = 64 * 1024
_ALLOWED_HOST_SUFFIXES = (
    "fbcdn.net",
    "cdninstagram.com",
    "fbsbx.com",
    "facebook.com",
    "fb.com",
    "instagram.com",
)


def _secrets_equal(left: str, right: str) -> bool:
    try:
        left_b = left.encode("utf-8")
        right_b = right.encode("utf-8")
    except UnicodeError:
        return False
    if len(left_b) != len(right_b):
        return False
    return hmac.compare_digest(left_b, right_b)


def verify_meta_signature(app_secret: str, body: bytes, header: str) -> bool:
    """Проверяет X-Hub-Signature-256: HMAC-SHA256 тела запроса ключом App Secret."""
    if not app_secret or not header.startswith(_SIGNATURE_PREFIX):
        return False
    received = header[len(_SIGNATURE_PREFIX) :].strip().lower()
    try:
        received_b = received.encode("ascii")
    except UnicodeEncodeError:
        return False
    expected_b = hmac.new(app_secret.encode("utf-8"), body, hashlib.sha256).hexdigest().encode("ascii")
    if len(received_b) != len(expected_b):
        return False
    return hmac.compare_digest(expected_b, received_b)


def is_allowed_media_url(url: str) -> bool:
    """HTTPS-URL только на публичных доменах CDN Meta, без логина и IP в хосте."""
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    if parsed.scheme != "https" or parsed.username or parsed.password:
        return False
    host = parsed.hostname
    if not host:
        return False
    try:
        host_ascii = host.encode("idna").decode("ascii").lower().rstrip(".")
    except UnicodeError:
        return False
    if not host_ascii or host_ascii == "localhost" or host_ascii.endswith(".local"):
        return False
    try:
        ipaddress.ip_address(host_ascii)
        return False
    except ValueError:
        pass
    return any(host_ascii == suffix or host_ascii.endswith("." + suffix) for suffix in _ALLOWED_HOST_SUFFIXES)


async def _host_resolves_to_public_ips(host: str) -> bool:
    try:
        infos = await asyncio.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError:
        return False
    if not infos:
        return False
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            return False
        if not ip.is_global:
            return False
    return True


class InstagramWebhookServer:
    """
    Обработчик Webhooks Instagram Messaging API.
    POST принимается только с верной подписью Meta. Вложения качаются
    только с публичных HTTPS-хостов CDN Meta, редиректы проверяются заново.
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
        self._runner: web.AppRunner | None = None

    async def start(self) -> None:
        if not self.cfg.ig_app_secret or not self.cfg.ig_webhook_verify_token:
            raise RuntimeError("Webhook запущен без IG_APP_SECRET или IG_WEBHOOK_VERIFY_TOKEN")

        app = web.Application(client_max_size=_MAX_BODY_BYTES)
        app.router.add_get("/webhook/instagram", self._handle_verify)
        app.router.add_post("/webhook/instagram", self._handle_event)
        app.router.add_get("/health", self._handle_health)

        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, self.cfg.ig_webhook_host, self.cfg.ig_webhook_port)
        await site.start()
        logger.info(
            "Instagram Webhook сервер запущен на http://%s:%s/webhook/instagram",
            self.cfg.ig_webhook_host,
            self.cfg.ig_webhook_port,
        )

    async def stop(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()

    async def _handle_health(self, request: web.Request) -> web.Response:
        return web.json_response({"status": "ok"})

    async def _handle_verify(self, request: web.Request) -> web.Response:
        mode = request.query.get("hub.mode", "")
        token = request.query.get("hub.verify_token", "")
        challenge = request.query.get("hub.challenge", "")
        expected = self.cfg.ig_webhook_verify_token

        if (
            mode == "subscribe"
            and expected
            and _secrets_equal(token, expected)
            and challenge
            and len(challenge) <= 256
            and challenge.isascii()
        ):
            logger.info("Instagram Webhook верифицирован.")
            return web.Response(text=challenge)
        return web.Response(status=403, text="Forbidden")

    async def _handle_event(self, request: web.Request) -> web.Response:
        body = await request.read()
        signature = request.headers.get(_SIGNATURE_HEADER, "")
        if not verify_meta_signature(self.cfg.ig_app_secret, body, signature):
            logger.warning("Отклонён webhook POST: неверная подпись %s", _SIGNATURE_HEADER)
            return web.Response(status=403, text="Forbidden")

        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            return web.Response(status=400, text="Bad Request")
        if not isinstance(payload, dict):
            return web.Response(status=400, text="Bad Request")

        entries = payload.get("entry") or []
        if not isinstance(entries, list):
            return web.Response(status=400, text="Bad Request")

        for entry in entries:
            if not isinstance(entry, dict):
                continue
            messaging = entry.get("messaging") or []
            if not isinstance(messaging, list):
                continue
            for event in messaging:
                if isinstance(event, dict):
                    await self._process_messaging_event(event)
        return web.Response(text="EVENT_RECEIVED")

    async def _process_messaging_event(self, event: dict) -> None:
        message = event.get("message") or {}
        if not isinstance(message, dict) or message.get("is_echo"):
            return

        mid = str(message.get("mid", ""))
        if not mid or self.storage.is_processed(mid):
            return

        sender_id = str((event.get("sender") or {}).get("id", "unknown"))
        attachments = message.get("attachments") or []
        if not isinstance(attachments, list) or not attachments:
            self.storage.mark_processed(mid, source="ig_webhook_text", sender=sender_id)
            return

        work_dir = self.cfg.temp_dir / f"wh_{uuid.uuid4().hex[:10]}"
        work_dir.mkdir(parents=True, exist_ok=True)
        files: list[MediaFile] = []
        source_url = ""

        async with aiohttp.ClientSession(trust_env=False) as session:
            for idx, att in enumerate(attachments):
                if not isinstance(att, dict):
                    continue
                att_type = str(att.get("type", "")).lower()
                att_url = str((att.get("payload") or {}).get("url", ""))
                if not att_url or not is_allowed_media_url(att_url):
                    logger.warning("Вложение webhook пропущено: URL вне доменов Meta")
                    continue

                is_video = att_type in {"video", "ig_reel", "share"}
                if is_video and not self.cfg.ig_download_reels:
                    continue
                if not is_video and not self.cfg.ig_download_photos:
                    continue

                ext = ".mp4" if is_video else ".jpg"
                out_path = work_dir / f"att_{idx}{ext}"
                try:
                    saved = await self._download_attachment(session, att_url, out_path)
                except Exception:
                    logger.warning("Не удалось скачать вложение webhook")
                    continue
                if not saved:
                    continue
                if not source_url:
                    source_url = att_url
                files.append(MediaFile(path=out_path, kind="video" if is_video else "photo"))

        bundle = MediaBundle(
            files=files,
            sender=f"ig:{sender_id}",
            source_url=source_url,
            source_label="Instagram Webhook",
            work_dir=work_dir,
        )
        try:
            if bundle.files:
                await self.on_media(bundle)
            self.storage.mark_processed(mid, source="ig_webhook", sender=bundle.sender, media_url=source_url)
        finally:
            bundle.cleanup()

    async def _download_attachment(self, session: aiohttp.ClientSession, url: str, dest: Path) -> bool:
        current = url
        timeout = aiohttp.ClientTimeout(total=120)
        for _ in range(_MAX_REDIRECTS + 1):
            if not is_allowed_media_url(current):
                logger.warning("Webhook URL отклонён: хост вне списка Meta")
                return False
            host = urlparse(current).hostname
            if host is None or not await _host_resolves_to_public_ips(host):
                logger.warning("Webhook URL отклонён: адрес хоста не публичный")
                return False

            async with session.get(current, allow_redirects=False, timeout=timeout) as resp:
                if resp.status in {301, 302, 303, 307, 308}:
                    location = resp.headers.get("Location", "")
                    if not location:
                        return False
                    current = urljoin(current, location)
                    continue
                if resp.status != 200:
                    logger.warning("Webhook вложение вернуло HTTP %s", resp.status)
                    return False
                return await self._write_limited(resp, dest)
        logger.warning("Webhook URL отклонён: слишком много редиректов")
        return False

    async def _write_limited(self, resp: aiohttp.ClientResponse, dest: Path) -> bool:
        written = 0
        try:
            with dest.open("wb") as handle:
                async for chunk in resp.content.iter_chunked(_CHUNK_BYTES):
                    written += len(chunk)
                    if written > _MAX_MEDIA_BYTES:
                        raise ValueError("attachment exceeds size limit")
                    handle.write(chunk)
        except Exception:
            dest.unlink(missing_ok=True)
            if written > _MAX_MEDIA_BYTES:
                logger.warning("Webhook вложение отклонено: файл больше лимита")
                return False
            raise
        if written == 0:
            dest.unlink(missing_ok=True)
            return False
        return True
