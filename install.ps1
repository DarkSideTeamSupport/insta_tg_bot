$ErrorActionPreference = "Stop"

Write-Host "==================================================" -ForegroundColor Cyan
Write-Host "  Установка Instagram Direct + Telegram Bot (Docker)" -ForegroundColor Cyan
Write-Host "==================================================" -ForegroundColor Cyan

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    Write-Host "Docker не найден. Установите Docker Desktop: https://www.docker.com/products/docker-desktop/" -ForegroundColor Red
    exit 1
}

if (-not (Test-Path ".env")) {
    Write-Host ""
    Write-Host "Файл .env не найден — быстрая настройка:" -ForegroundColor Yellow
    Copy-Item ".env.example" ".env"

    $tgToken = Read-Host "Введите TG_BOT_TOKEN (от @BotFather)"
    $tgChannel = Read-Host "Введите TG_CHANNEL_ID (например -1001234567890)"
    $tgAdmins = Read-Host "Введите TG_ADMIN_IDS (ваш Telegram ID)"
    $igChoice = Read-Host "Режим Instagram [1=instagrapi, 2=webhook, 3=disabled] (по умолчанию 1)"

    $igMode = "instagrapi"
    $igSid = ""
    $igUser = ""
    $igPass = ""
    $igProxy = ""
    $igVerify = ""
    $igAppSecret = ""

    if ($igChoice -eq "2") {
        $igMode = "webhook"
        $igVerify = Read-Host "Введите IG_WEBHOOK_VERIFY_TOKEN (Verify Token из панели Meta)"
        $igAppSecret = Read-Host "Введите IG_APP_SECRET (App Secret приложения Meta)"
    }
    elseif ($igChoice -eq "3") { $igMode = "disabled" }
    else {
        $igSid = Read-Host "Введите IG_SESSION_ID (рекомендуется; Enter чтобы пропустить)"
        if ([string]::IsNullOrWhiteSpace($igSid)) {
            $igUser = Read-Host "Введите IG_USERNAME"
            $igPass = Read-Host "Введите IG_PASSWORD"
        }
        $igProxy = Read-Host "Введите IG_PROXY (опционально; Enter если без прокси)"
    }

    $lines = Get-Content ".env"
    $map = @{
        "TG_BOT_TOKEN" = $tgToken
        "TG_CHANNEL_ID" = $tgChannel
        "TG_ADMIN_IDS" = $tgAdmins
        "IG_MODE" = $igMode
        "IG_SESSION_ID" = $igSid
        "IG_USERNAME" = $igUser
        "IG_PASSWORD" = $igPass
        "IG_PROXY" = $igProxy
        "IG_WEBHOOK_VERIFY_TOKEN" = $igVerify
        "IG_APP_SECRET" = $igAppSecret
    }
    $updated = foreach ($line in $lines) {
        $replaced = $false
        foreach ($k in $map.Keys) {
            if ($line -match "^$k=" -and -not [string]::IsNullOrEmpty($map[$k])) {
                "$k=$($map[$k])"
                $replaced = $true
                break
            }
        }
        if (-not $replaced) { $line }
    }
    Set-Content ".env" $updated -Encoding UTF8
    Write-Host "Файл .env создан." -ForegroundColor Green
}

New-Item -ItemType Directory -Force -Path "data\tmp" | Out-Null

Write-Host ""
Write-Host "Собираю и запускаю Docker-контейнер..." -ForegroundColor Cyan
docker compose up -d --build

Write-Host ""
Write-Host "Готово! Логи: docker compose logs -f" -ForegroundColor Green
Write-Host "Откройте бота в Telegram и отправьте /admin" -ForegroundColor Green
