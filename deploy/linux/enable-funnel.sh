#!/usr/bin/env bash
# Публичный HTTPS для sidecar через Tailscale Funnel.
#
# Зачем: у сервера может быть закрыт порт 443, но исходящие соединения
# работают. Funnel не открывает входящие порты: туннель строится изнутри.
# Адрес получается на домене tailnet, сертификат выпускает Tailscale.
#
# Использование:
#   sudo bash deploy/linux/enable-funnel.sh            # порт 8765
#   sudo bash deploy/linux/enable-funnel.sh 9000       # другой порт
#   sudo bash deploy/linux/enable-funnel.sh --off      # выключить
#
# Скрипт не устанавливает Tailscale и не выполняет вход: это интерактивные
# действия. Если Tailscale не готов, скрипт печатает точные команды.

set -euo pipefail

PORT=8765
ACTION="on"

if [[ "${1:-}" == "--off" ]]; then
  ACTION="off"
elif [[ -n "${1:-}" ]]; then
  PORT="$1"
fi

say() { printf '%s\n' "$*"; }
die() { printf 'Ошибка: %s\n' "$*" >&2; exit 1; }

command -v tailscale >/dev/null 2>&1 || die "Tailscale не установлен. Установите: curl -fsSL https://tailscale.com/install.sh | sh"

if ! tailscale status >/dev/null 2>&1; then
  say "Tailscale установлен, но вход не выполнен."
  say "Выполните от root:"
  say "  tailscale up"
  say "Откройте напечатанную ссылку, войдите и повторите этот скрипт."
  exit 1
fi

if [[ "$ACTION" == "off" ]]; then
  tailscale funnel reset
  say "Funnel выключен. Порт наружу больше не смотрит."
  exit 0
fi

# Sidecar должен отвечать локально, иначе Funnel отдаст ошибку 502.
if command -v curl >/dev/null 2>&1; then
  code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 "http://127.0.0.1:${PORT}/api/v1/health" || true)"
  if [[ "$code" != "200" && "$code" != "401" ]]; then
    say "Внимание: sidecar на 127.0.0.1:${PORT} не ответил (код ${code:-нет})."
    say "Проверьте: systemctl status mas-sidecar"
  fi
fi

# Funnel требует включённого HTTPS в tailnet. Команда сама печатает ссылку,
# если настройка не включена.
tailscale funnel --bg --https=443 "http://127.0.0.1:${PORT}"

name="$(tailscale status --json 2>/dev/null | grep -o '"DNSName"[[:space:]]*:[[:space:]]*"[^"]*"' | head -n 1 | cut -d'"' -f4)"
name="${name%.}"
say ""
# Sidecar отвечает 421 на чужое имя сервера (защита от DNS rebinding).
# Имя Funnel добавляется в MAS_ALLOWED_HOSTS, служба перезапускается.
ENV_FILE="${MAS_ENV_FILE:-/etc/mas/mas.env}"
if [[ -n "$name" && -f "$ENV_FILE" ]]; then
  if grep -q '^MAS_ALLOWED_HOSTS=' "$ENV_FILE"; then
    current="$(grep '^MAS_ALLOWED_HOSTS=' "$ENV_FILE" | tail -n 1 | cut -d= -f2-)"
    if [[ ",${current}," != *",${name},"* ]]; then
      sed -i "s|^MAS_ALLOWED_HOSTS=.*|MAS_ALLOWED_HOSTS=${current:+${current},}${name}|" "$ENV_FILE"
    fi
  else
    printf '\n# Имя Tailscale Funnel: без него sidecar отвечает 421.\nMAS_ALLOWED_HOSTS=%s\n' "$name" >> "$ENV_FILE"
  fi
  # Ссылки stream в ответах API v2 должны вести на публичный адрес.
  if ! grep -q '^MAS_PUBLIC_URL=' "$ENV_FILE"; then
    printf 'MAS_PUBLIC_URL=https://%s\n' "$name" >> "$ENV_FILE"
  fi
  if command -v systemctl >/dev/null 2>&1; then
    systemctl restart mas-sidecar 2>/dev/null || say "Перезапустите службу: systemctl restart mas-sidecar"
  fi
  say "Имя ${name} добавлено в MAS_ALLOWED_HOSTS (${ENV_FILE})."
elif [[ -n "$name" ]]; then
  say "Добавьте в настройки sidecar: MAS_ALLOWED_HOSTS=${name}"
fi
if [[ -n "$name" ]]; then
  say "Публичный адрес: https://${name}/app/"
else
  say "Публичный адрес смотрите в выводе: tailscale funnel status"
fi
say "Токен: sudo cat /var/lib/mas/api-token"
say "Выключить: sudo bash deploy/linux/enable-funnel.sh --off"
