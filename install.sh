#!/usr/bin/env bash
set -euo pipefail

echo "=================================================="
echo "  Установка Instagram Direct + Telegram Bot (Docker)"
echo "=================================================="

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# 1. Установка Docker и Docker Compose, если их ещё нет
if ! command -v docker >/dev/null 2>&1; then
  echo "[1/3] Docker не найден — устанавливаю Docker..."
  curl -fsSL https://get.docker.com | sh
  if command -v systemctl >/dev/null 2>&1; then
    systemctl enable --now docker || true
  fi
else
  echo "[1/3] Docker уже установлен: $(docker --version)"
fi

if docker compose version >/dev/null 2>&1; then
  COMPOSE_CMD="docker compose"
elif command -v docker-compose >/dev/null 2>&1; then
  COMPOSE_CMD="docker-compose"
else
  echo "Ошибка: плагин docker compose не найден. Установите docker-compose-plugin."
  exit 1
fi

# 2. Интерактивное создание .env (если его ещё нет)
if [ ! -f ".env" ]; then
  echo ""
  echo "[2/3] Файл .env не найден — быстрая настройка:"
  cp .env.example .env

  read -rp "Введите TG_BOT_TOKEN (от @BotFather): " TG_BOT_TOKEN
  read -rp "Введите TG_CHANNEL_ID (например -1001234567890): " TG_CHANNEL_ID
  read -rp "Введите TG_ADMIN_IDS (ваш Telegram ID, можно через запятую): " TG_ADMIN_IDS

  echo ""
  echo "Выберите режим Instagram Direct:"
  echo "  1) instagrapi (вход по IG_SESSION_ID или логину/паролю)"
  echo "  2) webhook    (официальный Meta API для Business/Creator)"
  echo "  3) disabled   (только скачивание по ссылкам в Telegram)"
  read -rp "Ваш выбор [1/2/3, по умолчанию 1]: " IG_CHOICE

  IG_MODE="instagrapi"
  IG_SESSION_ID=""
  IG_USERNAME=""
  IG_PASSWORD=""
  IG_PROXY=""
  IG_WEBHOOK_VERIFY_TOKEN=""
  IG_APP_SECRET=""

  case "${IG_CHOICE:-1}" in
    2)
      IG_MODE="webhook"
      read -rp "Введите IG_WEBHOOK_VERIFY_TOKEN (Verify Token из панели Meta): " IG_WEBHOOK_VERIFY_TOKEN
      read -rsp "Введите IG_APP_SECRET (App Secret приложения Meta): " IG_APP_SECRET
      echo ""
      ;;
    3)
      IG_MODE="disabled"
      ;;
    *)
      IG_MODE="instagrapi"
      read -rp "Введите IG_SESSION_ID (рекомендуется; Enter чтобы пропустить): " IG_SESSION_ID
      if [ -z "$IG_SESSION_ID" ]; then
        read -rp "Введите IG_USERNAME: " IG_USERNAME
        read -rsp "Введите IG_PASSWORD: " IG_PASSWORD
        echo ""
      fi
      read -rp "Введите IG_PROXY (опционально, например http://user:pass@ip:port; Enter если без прокси): " IG_PROXY
      ;;
  esac

  # Безопасная запись параметров в .env через Python или awk
  set_env() {
    local key="$1"
    local val="$2"
    if grep -q "^${key}=" .env; then
      awk -v k="$key" -v v="$val" 'BEGIN{FS=OFS="="} $1==k{$0=k"="v} {print}' .env > .env.tmp && mv .env.tmp .env
    else
      echo "${key}=${val}" >> .env
    fi
  }

  set_env "TG_BOT_TOKEN" "$TG_BOT_TOKEN"
  set_env "TG_CHANNEL_ID" "$TG_CHANNEL_ID"
  set_env "TG_ADMIN_IDS" "$TG_ADMIN_IDS"
  set_env "IG_MODE" "$IG_MODE"
  [ -n "$IG_SESSION_ID" ] && set_env "IG_SESSION_ID" "$IG_SESSION_ID"
  [ -n "$IG_USERNAME" ] && set_env "IG_USERNAME" "$IG_USERNAME"
  [ -n "$IG_PASSWORD" ] && set_env "IG_PASSWORD" "$IG_PASSWORD"
  [ -n "${IG_PROXY:-}" ] && set_env "IG_PROXY" "$IG_PROXY"
  [ -n "${IG_WEBHOOK_VERIFY_TOKEN:-}" ] && set_env "IG_WEBHOOK_VERIFY_TOKEN" "$IG_WEBHOOK_VERIFY_TOKEN"
  [ -n "${IG_APP_SECRET:-}" ] && set_env "IG_APP_SECRET" "$IG_APP_SECRET"

  echo "Файл .env создан."
else
  echo "[2/3] Найден существующий .env — использую его настройки."
fi

mkdir -p data/tmp

# 3. Сборка и запуск контейнера
echo ""
echo "[3/3] Собираю и запускаю Docker-контейнер..."
$COMPOSE_CMD up -d --build

echo ""
echo "=================================================="
echo "  Готово! Бот запущен в Docker."
echo "  Логи:       $COMPOSE_CMD logs -f"
echo "  Перезапуск: $COMPOSE_CMD restart"
echo "  Остановка:  $COMPOSE_CMD down"
echo "  Управление: откройте бота в Telegram и нажмите /admin"
echo "=================================================="


