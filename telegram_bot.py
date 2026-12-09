from __future__ import annotations

import html
import logging
import uuid
from typing import List, Set

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import (
    BotCommand,
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    InputMediaVideo,
    Message,
)

from config import Config
from downloader import MediaDownloader, extract_urls
from media_utils import (
    MediaBundle,
    MediaFile,
    build_caption,
    compress_video_to_target,
    format_size,
    get_platform_label,
)
from storage import StateStorage

logger = logging.getLogger(__name__)

LARGE_FILE_LABELS = {
    "compress": "Сжатие (ffmpeg)",
    "local_api": "Local API (до 2 ГБ)",
    "link_only": "Только ссылка",
}

QUALITY_CYCLE = [720, 1080, 0]
LARGE_MODE_CYCLE = ["compress", "local_api", "link_only"]


def _badge(val: bool) -> str:
    return "✅" if val else "❌"


def _quality_label(height: int) -> str:
    return "Макс." if int(height) == 0 else f"{int(height)}p"


class TelegramMediaBot:
    """
    Telegram-бот на aiogram 3 с интерактивной админ-панелью:
    - Inline-меню (/start, /admin, /menu, /status) для управления всеми настройками без перезапуска.
    - Красивое оформление ссылок в канале (YouTube, Instagram, TikTok и др. вместо длинных URL).
    - Обработка ссылок из канала и лички админов + приём медиа из Instagram Direct.
    """

    def __init__(
        self,
        cfg: Config,
        storage: StateStorage,
        downloader: MediaDownloader,
    ) -> None:
        self.cfg = cfg
        self.storage = storage
        self.downloader = downloader
        self._awaiting_admin_input: Set[int] = set()

        session = None
        if cfg.tg_local_bot_api_url:
            api_server = TelegramAPIServer.from_base(cfg.tg_local_bot_api_url, is_local=True)
            session = AiohttpSession(api=api_server)
            logger.info("Подключён локальный Telegram Bot API: %s", cfg.tg_local_bot_api_url)

        self.bot = Bot(
            token=cfg.tg_bot_token,
            session=session,
            default=DefaultBotProperties(parse_mode=ParseMode.HTML),
        )
        self.dp = Dispatcher()
        self.router = Router()
        self._register_handlers()
        self.dp.include_router(self.router)

    def _is_admin(self, user_id: int | None) -> bool:
        admins = self.storage.get_all_admin_ids(self.cfg)
        if not admins:
            return True
        return user_id is not None and user_id in admins

    # ---------- Keyboards & Views ----------

    def _main_menu_view(self) -> tuple[str, InlineKeyboardMarkup]:
        paused = bool(self.storage.get_setting("ig_paused", False))
        ig_state = (
            "отключён"
            if self.cfg.ig_mode == "disabled"
            else ("⏸ на паузе" if paused else f"🟢 активен ({self.cfg.ig_mode})")
        )
        total = self.storage.count_processed()
        text = (
            "<b>🎛 Панель управления ботом</b>\n\n"
            f"• <b>Instagram Direct:</b> {ig_state}\n"
            f"• <b>Целевой канал:</b> <code>{self.cfg.tg_channel_id}</code>\n"
            f"• <b>Опубликовано медиа:</b> <code>{total}</code>\n\n"
            "Выберите раздел ниже или просто отправьте ссылку на YouTube / Instagram:"
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text="📊 Статус и статистика", callback_data="menu:status"),
                    InlineKeyboardButton(text="📥 Instagram Direct", callback_data="menu:direct"),
                ],
                [
                    InlineKeyboardButton(text="🔗 Ссылки и площадки", callback_data="menu:links"),
                    InlineKeyboardButton(text="⚙️ Оформление и файлы", callback_data="menu:format"),
                ],
                [
                    InlineKeyboardButton(text="📜 Последние логи", callback_data="menu:logs"),
                    InlineKeyboardButton(text="👥 Админы", callback_data="menu:admins"),
                ],
                [
                    InlineKeyboardButton(text="📎 Как скачать ссылку", callback_data="menu:help"),
                ],
            ]
        )
        return text, kb

    def _status_view(self) -> tuple[str, InlineKeyboardMarkup]:
        paused = bool(self.storage.get_setting("ig_paused", False))
        p_min = self.storage.get_setting("ig_poll_min_seconds", self.cfg.ig_poll_min_seconds)
        p_max = self.storage.get_setting("ig_poll_max_seconds", self.cfg.ig_poll_max_seconds)
        large_mode = str(self.storage.get_setting("tg_large_file_mode", self.cfg.tg_large_file_mode))
        max_h = int(self.storage.get_setting("ytdlp_max_height", self.cfg.ytdlp_max_height))

        cnt_direct = self.storage.count_processed("ig_direct") + self.storage.count_processed("ig_webhook")
        cnt_links = self.storage.count_processed("tg_link")
        cnt_total = self.storage.count_processed()

        text = (
            "<b>📊 Статус и статистика</b>\n\n"
            f"• <b>Режим Instagram:</b> <code>{self.cfg.ig_mode}</code>"
            f"{' (⏸ пауза)' if paused else ''}\n"
            f"• <b>Интервал Direct:</b> <code>{p_min}–{p_max} сек</code>\n"
            f"• <b>Качество видео:</b> <code>{_quality_label(max_h)}</code>\n"
            f"• <b>Файлы &gt;50 МБ:</b> <code>{LARGE_FILE_LABELS.get(large_mode, large_mode)}</code>\n"
            f"• <b>Канал:</b> <code>{self.cfg.tg_channel_id}</code>\n\n"
            "<b>Обработано:</b>\n"
            f"• Из Instagram Direct: <code>{cnt_direct}</code>\n"
            f"• По ссылкам в Telegram: <code>{cnt_links}</code>\n"
            f"• Всего: <code>{cnt_total}</code>"
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text="🔄 Обновить", callback_data="menu:status"),
                    InlineKeyboardButton(text="⬅️ В меню", callback_data="menu:main"),
                ]
            ]
        )
        return text, kb

    def _direct_view(self) -> tuple[str, InlineKeyboardMarkup]:
        paused = bool(self.storage.get_setting("ig_paused", False))
        reels = bool(self.storage.get_setting("ig_download_reels", self.cfg.ig_download_reels))
        photos = bool(self.storage.get_setting("ig_download_photos", self.cfg.ig_download_photos))
        albums = bool(self.storage.get_setting("ig_download_albums", self.cfg.ig_download_albums))
        p_min = self.storage.get_setting("ig_poll_min_seconds", self.cfg.ig_poll_min_seconds)
        p_max = self.storage.get_setting("ig_poll_max_seconds", self.cfg.ig_poll_max_seconds)

        text = (
            "<b>📥 Настройки Instagram Direct</b>\n\n"
            f"• Режим: <code>{self.cfg.ig_mode}</code>\n"
            f"• Мониторинг: <b>{'⏸ на паузе' if paused else '🟢 работает'}</b>\n"
            f"• Интервал опроса: <code>{p_min}–{p_max} сек</code>\n\n"
            "Нажмите на пункт, чтобы переключить:"
        )
        pause_btn_text = "▶️ Возобновить Direct" if paused else "⏸ Поставить Direct на паузу"
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text=pause_btn_text, callback_data="toggle:ig_paused:direct")],
                [
                    InlineKeyboardButton(text=f"🎬 Reels: {_badge(reels)}", callback_data="toggle:ig_download_reels:direct"),
                    InlineKeyboardButton(text=f"🖼 Фото: {_badge(photos)}", callback_data="toggle:ig_download_photos:direct"),
                ],
                [
                    InlineKeyboardButton(text=f"📚 Альбомы: {_badge(albums)}", callback_data="toggle:ig_download_albums:direct"),
                    InlineKeyboardButton(text=f"⏱ Интервал ({p_min}-{p_max}с)", callback_data="menu:intervals"),
                ],
                [InlineKeyboardButton(text="⬅️ В меню", callback_data="menu:main")],
            ]
        )
        return text, kb

    def _intervals_view(self) -> tuple[str, InlineKeyboardMarkup]:
        p_min = int(self.storage.get_setting("ig_poll_min_seconds", self.cfg.ig_poll_min_seconds))
        p_max = int(self.storage.get_setting("ig_poll_max_seconds", self.cfg.ig_poll_max_seconds))

        presets = [
            (10, 30, "Быстро (10–30 сек)"),
            (15, 60, "Баланс (15–60 сек)"),
            (30, 120, "Бережно (30–120 сек)"),
            (60, 180, "Минимум запросов (60–180 сек)"),
        ]
        rows = []
        for mn, mx, title in presets:
            mark = "🔘 " if (p_min == mn and p_max == mx) else ""
            rows.append([InlineKeyboardButton(text=f"{mark}{title}", callback_data=f"interval:{mn}:{mx}")])
        rows.append([InlineKeyboardButton(text="⬅️ Назад к Direct", callback_data="menu:direct")])

        text = (
            "<b>⏱ Интервал опроса Instagram Direct</b>\n\n"
            f"Текущий: <code>{p_min}–{p_max} сек</code>\n"
            "При активности бот опрашивает с минимальным интервалом, а в простое замедляется до максимального."
        )
        return text, InlineKeyboardMarkup(inline_keyboard=rows)

    def _links_view(self) -> tuple[str, InlineKeyboardMarkup]:
        en_ig = bool(self.storage.get_setting("link_enable_instagram", self.cfg.link_enable_instagram))
        en_sh = bool(self.storage.get_setting("link_enable_yt_shorts", self.cfg.link_enable_yt_shorts))
        en_yt = bool(self.storage.get_setting("link_enable_yt_video", self.cfg.link_enable_yt_video))
        max_h = int(self.storage.get_setting("ytdlp_max_height", self.cfg.ytdlp_max_height))

        text = (
            "<b>🔗 Скачивание по ссылкам (канал и личка)</b>\n\n"
            "Выберите разрешённые площадки и максимальное качество видео:"
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text=f"📸 Instagram (Reels/Фото/Альбомы): {_badge(en_ig)}", callback_data="toggle:link_enable_instagram:links")],
                [InlineKeyboardButton(text=f"🎬 YouTube Shorts: {_badge(en_sh)}", callback_data="toggle:link_enable_yt_shorts:links")],
                [InlineKeyboardButton(text=f"📺 YouTube видео: {_badge(en_yt)}", callback_data="toggle:link_enable_yt_video:links")],
                [InlineKeyboardButton(text=f"🎞 Качество видео: {_quality_label(max_h)} (нажми для смены)", callback_data="cycle:quality")],
                [InlineKeyboardButton(text="⬅️ В меню", callback_data="menu:main")],
            ]
        )
        return text, kb

    def _format_view(self) -> tuple[str, InlineKeyboardMarkup]:
        show_sender = bool(self.storage.get_setting("log_show_sender", self.cfg.log_show_sender))
        show_link = bool(self.storage.get_setting("log_show_link", self.cfg.log_show_link))
        show_size = bool(self.storage.get_setting("log_show_size", self.cfg.log_show_size))
        large_mode = str(self.storage.get_setting("tg_large_file_mode", self.cfg.tg_large_file_mode))

        preview_lines = []
        if show_sender:
            preview_lines.append("<b>Отправитель:</b> @username")
        if show_link:
            preview_lines.append('<b>Ссылка:</b> <a href="https://www.youtube.com/shorts/example">YouTube</a>')
        if show_size:
            preview_lines.append("<b>Вес:</b> 8.45 МБ")
        preview = "\n".join(preview_lines) or "<i>(подпись отключена)</i>"

        text = (
            "<b>⚙️ Оформление постов и файлы &gt;50 МБ</b>\n\n"
            "<b>Пример подписи в канале:</b>\n"
            f"{preview}\n\n"
            f"<b>Стратегия для файлов &gt;{self.cfg.tg_max_file_size_mb} МБ:</b> "
            f"<code>{LARGE_FILE_LABELS.get(large_mode, large_mode)}</code>"
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text=f"👤 Отправитель: {_badge(show_sender)}", callback_data="toggle:log_show_sender:format")],
                [InlineKeyboardButton(text=f"🔗 Ссылка (YouTube / Instagram): {_badge(show_link)}", callback_data="toggle:log_show_link:format")],
                [InlineKeyboardButton(text=f"💾 Вес файла: {_badge(show_size)}", callback_data="toggle:log_show_size:format")],
                [InlineKeyboardButton(text=f"📦 >50 МБ: {LARGE_FILE_LABELS.get(large_mode, large_mode)}", callback_data="cycle:large_mode")],
                [InlineKeyboardButton(text="⬅️ В меню", callback_data="menu:main")],
            ]
        )
        return text, kb

    def _logs_view(self) -> tuple[str, InlineKeyboardMarkup]:
        items = self.storage.get_recent_items(limit=10)
        if not items:
            body = "<i>Пока нет обработанных медиафайлов.</i>"
        else:
            lines = []
            for idx, it in enumerate(items, 1):
                src_icon = "📥" if it["source"].startswith("ig_") else "🔗"
                label = get_platform_label(it["media_url"]) if it["media_url"] else "Медиа"
                sender = html.escape(it["sender"])
                if it["media_url"]:
                    safe_url = html.escape(it["media_url"], quote=True)
                    link_part = f'<a href="{safe_url}">{html.escape(label)}</a>'
                else:
                    link_part = html.escape(label)
                lines.append(f"{idx}. {src_icon} <code>{it['time_str']}</code> | {sender} | {link_part}")
            body = "\n".join(lines)

        text = f"<b>📜 Последние 10 публикаций</b>\n\n{body}"
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text="🔄 Обновить", callback_data="menu:logs"),
                    InlineKeyboardButton(text="⬅️ В меню", callback_data="menu:main"),
                ]
            ]
        )
        return text, kb

    def _admins_view(self) -> tuple[str, InlineKeyboardMarkup]:
        env_admins = sorted(self.cfg.tg_admin_ids)
        extra_admins = sorted(int(x) for x in (self.storage.get_setting("extra_admin_ids", []) or []))

        lines = ["<b>👥 Администраторы бота</b>\n"]
        lines.append("<b>Из .env (постоянные):</b>")
        lines.append(", ".join(f"<code>{a}</code>" for a in env_admins) if env_admins else "<i>не заданы</i>")
        lines.append("\n<b>Добавленные через бота:</b>")
        lines.append(", ".join(f"<code>{a}</code>" for a in extra_admins) if extra_admins else "<i>нет</i>")

        rows = [[InlineKeyboardButton(text="➕ Добавить админа по ID", callback_data="admin:add")]]
        for uid in extra_admins:
            rows.append([InlineKeyboardButton(text=f"🗑 Удалить {uid}", callback_data=f"admin:del:{uid}")])
        rows.append([InlineKeyboardButton(text="⬅️ В меню", callback_data="menu:main")])

        return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)

    def _help_view(self) -> tuple[str, InlineKeyboardMarkup]:
        text = (
            "<b>📎 Скачивание по ссылкам</b>\n\n"
            "Вы можете отправлять ссылки двумя способами:\n"
            "1. Опубликовать ссылку прямо в подключённом канале — бот скачает медиа и ответит постом.\n"
            "2. Отправить ссылку боту в этот чат — бот скачает медиа и сразу опубликует в канал.\n\n"
            "<b>Поддерживаются:</b> Instagram (Reels, фото, альбомы), YouTube Shorts, видео YouTube.\n"
            "В подписи ссылка оформляется аккуратно (например, <b>YouTube</b> или <b>Instagram</b> вместо длинного URL)."
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="⬅️ В меню", callback_data="menu:main")]]
        )
        return text, kb

    async def _edit_or_send(
        self,
        callback: CallbackQuery,
        text: str,
        kb: InlineKeyboardMarkup,
    ) -> None:
        if callback.message:
            try:
                await callback.message.edit_text(
                    text,
                    reply_markup=kb,
                    disable_web_page_preview=True,
                )
            except TelegramBadRequest as exc:
                if "message is not modified" not in str(exc).lower():
                    raise
        await callback.answer()

    # ---------- Handlers ----------

    def _register_handlers(self) -> None:
        @self.router.message(Command("start", "admin", "menu"))
        async def cmd_menu(message: Message) -> None:
            uid = message.from_user.id if message.from_user else None
            if uid in self._awaiting_admin_input:
                self._awaiting_admin_input.discard(uid)

            if not self._is_admin(uid):
                await message.answer(
                    "👋 Этот бот работает в приватном режиме.\n"
                    f"Ваш Telegram ID: <code>{uid}</code>\n"
                    "Передайте этот ID администратору, чтобы получить доступ к панели управления."
                )
                return

            text, kb = self._main_menu_view()
            await message.answer(text, reply_markup=kb, disable_web_page_preview=True)

        @self.router.message(Command("status"))
        async def cmd_status(message: Message) -> None:
            uid = message.from_user.id if message.from_user else None
            if not self._is_admin(uid):
                return
            text, kb = self._status_view()
            await message.answer(text, reply_markup=kb, disable_web_page_preview=True)

        @self.router.callback_query()
        async def on_callback(callback: CallbackQuery) -> None:
            uid = callback.from_user.id if callback.from_user else None
            if not self._is_admin(uid):
                await callback.answer("Нет доступа к админ-панели.", show_alert=True)
                return

            data = callback.data or ""
            if uid in self._awaiting_admin_input and data != "admin:add":
                self._awaiting_admin_input.discard(uid)

            if data == "menu:main":
                text, kb = self._main_menu_view()
                await self._edit_or_send(callback, text, kb)
            elif data == "menu:status":
                text, kb = self._status_view()
                await self._edit_or_send(callback, text, kb)
            elif data == "menu:direct":
                text, kb = self._direct_view()
                await self._edit_or_send(callback, text, kb)
            elif data == "menu:intervals":
                text, kb = self._intervals_view()
                await self._edit_or_send(callback, text, kb)
            elif data == "menu:links":
                text, kb = self._links_view()
                await self._edit_or_send(callback, text, kb)
            elif data == "menu:format":
                text, kb = self._format_view()
                await self._edit_or_send(callback, text, kb)
            elif data == "menu:logs":
                text, kb = self._logs_view()
                await self._edit_or_send(callback, text, kb)
            elif data == "menu:admins":
                text, kb = self._admins_view()
                await self._edit_or_send(callback, text, kb)
            elif data == "menu:help":
                text, kb = self._help_view()
                await self._edit_or_send(callback, text, kb)
            elif data.startswith("toggle:"):
                _, key, screen = data.split(":", 2)
                self.storage.toggle_setting(key)
                if screen == "direct":
                    text, kb = self._direct_view()
                elif screen == "links":
                    text, kb = self._links_view()
                else:
                    text, kb = self._format_view()
                await self._edit_or_send(callback, text, kb)
            elif data.startswith("interval:"):
                _, mn_s, mx_s = data.split(":", 2)
                self.storage.set_setting("ig_poll_min_seconds", int(mn_s))
                self.storage.set_setting("ig_poll_max_seconds", int(mx_s))
                text, kb = self._intervals_view()
                await self._edit_or_send(callback, text, kb)
            elif data == "cycle:quality":
                cur = int(self.storage.get_setting("ytdlp_max_height", self.cfg.ytdlp_max_height))
                idx = QUALITY_CYCLE.index(cur) if cur in QUALITY_CYCLE else 0
                nxt = QUALITY_CYCLE[(idx + 1) % len(QUALITY_CYCLE)]
                self.storage.set_setting("ytdlp_max_height", nxt)
                text, kb = self._links_view()
                await self._edit_or_send(callback, text, kb)
            elif data == "cycle:large_mode":
                cur = str(self.storage.get_setting("tg_large_file_mode", self.cfg.tg_large_file_mode))
                idx = LARGE_MODE_CYCLE.index(cur) if cur in LARGE_MODE_CYCLE else 0
                nxt = LARGE_MODE_CYCLE[(idx + 1) % len(LARGE_MODE_CYCLE)]
                self.storage.set_setting("tg_large_file_mode", nxt)
                text, kb = self._format_view()
                await self._edit_or_send(callback, text, kb)
            elif data == "admin:add":
                if uid is not None:
                    self._awaiting_admin_input.add(uid)
                kb = InlineKeyboardMarkup(
                    inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="menu:admins")]]
                )
                await self._edit_or_send(
                    callback,
                    "<b>➕ Добавление администратора</b>\n\n"
                    "Отправьте числовой Telegram ID нового администратора (например: <code>987654321</code>).",
                    kb,
                )
            elif data.startswith("admin:del:"):
                target_id = int(data.split(":")[2])
                self.storage.remove_admin_id(target_id)
                text, kb = self._admins_view()
                await self._edit_or_send(callback, text, kb)
            else:
                await callback.answer()

        @self.router.channel_post(F.chat.id == self.cfg.tg_channel_id)
        async def on_channel_post(message: Message) -> None:
            text = message.text or message.caption or ""
            urls = extract_urls(text)
            if not urls:
                return

            sender = message.author_signature or (
                message.chat.title if message.chat and message.chat.title else "Канал"
            )
            for url in urls:
                allowed, _ = self.downloader.is_url_allowed(url)
                if not allowed:
                    continue
                await self._handle_link_download(url=url, sender=sender, reply_to_id=message.message_id)

        @self.router.message(F.chat.type == "private")
        async def on_private_message(message: Message) -> None:
            uid = message.from_user.id if message.from_user else None
            if not self._is_admin(uid):
                return

            raw_text = (message.text or message.caption or "").strip()

            # Ожидаем ввод ID нового админа
            if uid in self._awaiting_admin_input:
                if raw_text.isdigit():
                    new_admin_id = int(raw_text)
                    self.storage.add_admin_id(new_admin_id)
                    self._awaiting_admin_input.discard(uid)
                    text, kb = self._admins_view()
                    await message.answer(
                        f"✅ Админ <code>{new_admin_id}</code> добавлен.\n\n{text}",
                        reply_markup=kb,
                    )
                else:
                    await message.answer("Введите корректный числовой Telegram ID (только цифры) или нажмите /admin для отмены.")
                return

            urls = extract_urls(raw_text)
            if not urls:
                text, kb = self._main_menu_view()
                await message.answer(text, reply_markup=kb, disable_web_page_preview=True)
                return

            sender = (
                f"@{message.from_user.username}"
                if message.from_user and message.from_user.username
                else str(uid or "admin")
            )
            menu_kb = InlineKeyboardMarkup(
                inline_keyboard=[[InlineKeyboardButton(text="🎛 Открыть меню", callback_data="menu:main")]]
            )
            for url in urls:
                allowed, kind = self.downloader.is_url_allowed(url)
                if not allowed:
                    await message.answer(
                        f"⚠️ Ссылка пропущена (площадка отключена в админке или не поддерживается): {get_platform_label(url)}",
                        reply_markup=menu_kb,
                    )
                    continue

                platform = get_platform_label(url)
                status_msg = await message.answer(f"⏳ Скачиваю медиа с <b>{html.escape(platform)}</b>...")
                ok = await self._handle_link_download(url=url, sender=sender)
                if ok:
                    await status_msg.edit_text(
                        f"✅ Готово! Медиа с <b>{html.escape(platform)}</b> опубликовано в канал.",
                        reply_markup=menu_kb,
                    )
                else:
                    await status_msg.edit_text(
                        f"❌ Не удалось скачать ссылку с <b>{html.escape(platform)}</b>. Проверьте логи консоли.",
                        reply_markup=menu_kb,
                    )

    # ---------- Media sending ----------

    async def _handle_link_download(
        self,
        url: str,
        sender: str,
        reply_to_id: int | None = None,
    ) -> bool:
        bundle: MediaBundle | None = None
        try:
            bundle = await self.downloader.download_from_url(url=url, sender=sender)
            if not bundle.files:
                logger.warning("По ссылке %s не найдено медиафайлов.", url)
                return False
            await self.send_bundle_to_channel(bundle, reply_to_message_id=reply_to_id)
            self.storage.mark_processed(
                item_id=f"link_{uuid.uuid4().hex[:12]}",
                source="tg_link",
                sender=sender,
                media_url=url,
            )
            return True
        except Exception as exc:
            logger.exception("Ошибка скачивания по ссылке %s: %s", url, exc)
            return False
        finally:
            if bundle is not None:
                bundle.cleanup()

    async def _prepare_file_for_limit(self, mf: MediaFile) -> tuple[MediaFile | None, str]:
        large_mode = str(self.storage.get_setting("tg_large_file_mode", self.cfg.tg_large_file_mode))
        max_mb = 1950 if (large_mode == "local_api" and self.cfg.tg_local_bot_api_url) else self.cfg.tg_max_file_size_mb
        max_bytes = max_mb * 1024 * 1024
        if mf.size_bytes <= max_bytes:
            return mf, ""

        if large_mode == "compress" and mf.kind == "video":
            logger.info(
                "Файл %s (%s) больше лимита %d МБ — сжимаю через ffmpeg...",
                mf.path.name,
                format_size(mf.size_bytes),
                max_mb,
            )
            compressed = await compress_video_to_target(mf.path, max_mb - 1)
            if compressed and compressed.exists():
                new_mf = MediaFile(path=compressed, kind="video")
                if new_mf.size_bytes <= max_bytes:
                    return new_mf, f"Сжато с {format_size(mf.size_bytes)} до {format_size(new_mf.size_bytes)}"

        note = (
            f"Файл превышает лимит Telegram ({format_size(mf.size_bytes)} > {max_mb} МБ). "
            "Отправлена только ссылка."
        )
        return None, note

    async def send_bundle_to_channel(
        self,
        bundle: MediaBundle,
        reply_to_message_id: int | None = None,
    ) -> None:
        if not bundle.files:
            return

        ready_files: List[MediaFile] = []
        notes: List[str] = []

        for mf in bundle.files:
            prepared, note = await self._prepare_file_for_limit(mf)
            if note:
                notes.append(note)
            if prepared is not None:
                ready_files.append(prepared)

        extra_note = " | ".join(notes)

        if not ready_files:
            caption = build_caption(self.cfg, bundle, storage=self.storage, extra_note=extra_note)
            await self.bot.send_message(
                chat_id=self.cfg.tg_channel_id,
                text=caption or bundle.source_url,
                reply_to_message_id=reply_to_message_id,
                disable_web_page_preview=False,
            )
            return

        bundle.files = ready_files
        caption = build_caption(self.cfg, bundle, storage=self.storage, extra_note=extra_note)

        if len(ready_files) == 1:
            mf = ready_files[0]
            input_file = FSInputFile(mf.path)
            if mf.kind == "video":
                await self.bot.send_video(
                    chat_id=self.cfg.tg_channel_id,
                    video=input_file,
                    caption=caption,
                    supports_streaming=True,
                    reply_to_message_id=reply_to_message_id,
                )
            else:
                await self.bot.send_photo(
                    chat_id=self.cfg.tg_channel_id,
                    photo=input_file,
                    caption=caption,
                    reply_to_message_id=reply_to_message_id,
                )
            return

        for chunk_start in range(0, len(ready_files), 10):
            chunk = ready_files[chunk_start : chunk_start + 10]
            media_group = []
            for idx, mf in enumerate(chunk):
                item_caption = caption if (chunk_start == 0 and idx == 0) else None
                input_file = FSInputFile(mf.path)
                if mf.kind == "video":
                    media_group.append(
                        InputMediaVideo(
                            media=input_file,
                            caption=item_caption,
                            supports_streaming=True,
                        )
                    )
                else:
                    media_group.append(InputMediaPhoto(media=input_file, caption=item_caption))

            await self.bot.send_media_group(
                chat_id=self.cfg.tg_channel_id,
                media=media_group,
                reply_to_message_id=reply_to_message_id if chunk_start == 0 else None,
            )

    async def start_polling(self) -> None:
        await self.bot.set_my_commands(
            [
                BotCommand(command="start", description="Открыть панель управления"),
                BotCommand(command="admin", description="Админ-панель"),
                BotCommand(command="status", description="Статус и статистика"),
            ]
        )
        logger.info("Telegram-бот запущен (канал: %s).", self.cfg.tg_channel_id)
        await self.dp.start_polling(
            self.bot,
            allowed_updates=["message", "channel_post", "callback_query"],
        )

    async def close(self) -> None:
        await self.bot.session.close()
