from __future__ import annotations

import asyncio
import logging
import signal
import sys

from config import Config
from downloader import MediaDownloader
from instagram_poller import InstagramDirectPoller
from instagram_webhook import InstagramWebhookServer
from storage import StateStorage
from telegram_bot import TelegramMediaBot


def setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        stream=sys.stdout,
    )


async def _run_ig_safe(poller: InstagramDirectPoller, logger: logging.Logger) -> None:
    try:
        await poller.run()
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.error(
            "Мониторинг Instagram остановлен из-за ошибки: %s\n"
            "Telegram-бот продолжает работать для скачивания ссылок и админ-панели.",
            exc,
            exc_info=True,
        )


async def run_app() -> None:
    setup_logging()
    logger = logging.getLogger("main")

    cfg = Config.load()
    storage = StateStorage(cfg.db_path, cfg=cfg)
    downloader = MediaDownloader(cfg, storage=storage)
    tg_bot = TelegramMediaBot(cfg=cfg, storage=storage, downloader=downloader)

    poller: InstagramDirectPoller | None = None
    webhook_server: InstagramWebhookServer | None = None
    bg_tasks: list[asyncio.Task] = []

    if cfg.ig_mode == "instagrapi":
        poller = InstagramDirectPoller(
            cfg=cfg,
            storage=storage,
            on_media=tg_bot.send_bundle_to_channel,
        )
        downloader.set_ig_client(poller.client)
        bg_tasks.append(asyncio.create_task(_run_ig_safe(poller, logger), name="ig_poller"))
    elif cfg.ig_mode == "webhook":
        webhook_server = InstagramWebhookServer(
            cfg=cfg,
            storage=storage,
            on_media=tg_bot.send_bundle_to_channel,
        )
        await webhook_server.start()
    else:
        logger.info("Мониторинг Instagram Direct отключён (IG_MODE=disabled). Работает только Telegram-бот.")

    tg_task = asyncio.create_task(tg_bot.start_polling(), name="tg_bot")
    stop_event = asyncio.Event()

    def _signal_handler() -> None:
        logger.info("Получен сигнал остановки, завершаю работу...")
        stop_event.set()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _signal_handler)
        except NotImplementedError:
            pass

    try:
        await asyncio.wait(
            [tg_task, asyncio.create_task(stop_event.wait(), name="stop_waiter")],
            return_when=asyncio.FIRST_COMPLETED,
        )
    finally:
        if poller is not None:
            poller.stop()
        if webhook_server is not None:
            await webhook_server.stop()
        for t in [*bg_tasks, tg_task]:
            if not t.done():
                t.cancel()
        await asyncio.gather(*bg_tasks, tg_task, return_exceptions=True)
        await tg_bot.close()
        storage.close()
        logger.info("Бот остановлен.")


if __name__ == "__main__":
    try:
        asyncio.run(run_app())
    except KeyboardInterrupt:
        pass
