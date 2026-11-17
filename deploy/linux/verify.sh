#!/usr/bin/env bash
# Проверка установленного sidecar на сервере.
#
# Запуск от root:
#   sudo bash deploy/linux/verify.sh
#   sudo bash deploy/linux/verify.sh 9000     # другой порт
#
# Скрипт ничего не меняет. Он печатает OK, WARN или FAIL по каждому пункту
# и завершается с кодом 1, если есть хотя бы один FAIL.
#
# Что проверяется: служба systemd, права каталогов, токен, /health с токеном,
# модель, страница PWA, manifest, свободное место и память.

set -uo pipefail

PORT="${1:-${MAS_PORT:-8765}}"
DATA="${MAS_DATA_DIR:-/var/lib/mas}"
ENV_FILE="/etc/mas/mas.env"
UNIT="mas-sidecar"
BASE="http://127.0.0.1:${PORT}"

fails=0
warns=0

ok() { printf 'OK    %s\n' "$*"; }
warn() { printf 'WARN  %s\n' "$*"; warns=$((warns + 1)); }
bad() { printf 'FAIL  %s\n' "$*"; fails=$((fails + 1)); }
head2() { printf '\n== %s ==\n' "$*"; }

head2 "Служба"

if command -v systemctl >/dev/null 2>&1; then
  state="$(systemctl is-active "$UNIT" 2>/dev/null || true)"
  [[ "$state" == "active" ]] && ok "служба $UNIT активна" || bad "служба $UNIT: ${state:-нет ответа}"

  enabled="$(systemctl is-enabled "$UNIT" 2>/dev/null || true)"
  [[ "$enabled" == "enabled" ]] && ok "автозапуск включён" || warn "автозапуск: ${enabled:-нет}"

  user="$(systemctl show -p User --value "$UNIT" 2>/dev/null || true)"
  [[ "$user" == "mas" ]] && ok "служба работает от пользователя mas" || warn "пользователь службы: ${user:-неизвестен}"
else
  warn "systemctl не найден: проверяются только файлы и HTTP"
fi

head2 "Файлы и права"

perm() {
  # perm <путь> <ожидаемые права> <что это>
  local path="$1" want="$2" label="$3"
  if [[ ! -e "$path" ]]; then
    bad "$label не найден: $path"
    return
  fi
  local got
  got="$(stat -c '%a' "$path" 2>/dev/null || echo '?')"
  if [[ "$got" == "$want" ]]; then
    ok "$label: $path, права $got"
  else
    warn "$label: $path, права $got, ожидались $want"
  fi
}

perm "$DATA" "750" "каталог данных"
perm "$DATA/api-token" "600" "токен"
perm "$ENV_FILE" "600" "настройки"

if [[ -r "$DATA/api-token" ]]; then
  token="$(tr -d '\r\n' < "$DATA/api-token")"
  [[ -n "$token" ]] && ok "токен читается, длина ${#token}" || bad "файл токена пуст"
else
  token=""
  bad "нет доступа к $DATA/api-token: запустите скрипт от root"
fi

head2 "HTTP"

if command -v curl >/dev/null 2>&1; then
  code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 "${BASE}/api/v1/health" 2>/dev/null)"
  code="${code:-000}"
  if [[ "$code" == "401" || "$code" == "200" ]]; then
    ok "/api/v1/health отвечает ($code)"
  else
    bad "/api/v1/health: код ${code}"
  fi

  if [[ -n "$token" ]]; then
    body="$(curl -s --max-time 5 -H "Authorization: Bearer ${token}" "${BASE}/api/v1/health" || true)"
    if [[ "$body" == *'"status":"ok"'* ]]; then
      ok "токен принят"
    else
      bad "health с токеном: ${body:-нет ответа}"
    fi
    model="$(printf '%s' "$body" | sed -n 's/.*"model_loaded":"\([^"]*\)".*/\1/p')"
    if [[ -n "$model" ]]; then
      ok "модель загружена: $model"
    elif [[ "$body" == *'"model_loaded":null'* ]]; then
      warn "модель ещё грузится (model_loaded: null)"
    fi
    code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 "${BASE}/api/v1/models" -H "Authorization: Bearer ${token}" 2>/dev/null)"
    code="${code:-000}"
    [[ "$code" == "200" ]] && ok "/api/v1/models отвечает" || bad "/api/v1/models: код ${code}"
  fi

  code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 "${BASE}/app/" 2>/dev/null)"
  code="${code:-000}"
  [[ "$code" == "200" ]] && ok "страница PWA /app/ отвечает" || bad "страница PWA: код ${code}"

  type="$(curl -s -o /dev/null -w '%{content_type}' --max-time 5 "${BASE}/app/manifest.webmanifest" || true)"
  [[ "$type" == application/manifest+json* ]] && ok "manifest: $type" || warn "manifest: ${type:-нет ответа}"

  code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 "${BASE}/app/icon-180.png" 2>/dev/null)"
  code="${code:-000}"
  [[ "$code" == "200" ]] && ok "значок для iPhone отдаётся" || warn "значок icon-180.png: код ${code}"
else
  warn "curl не найден: HTTP не проверялся"
fi

head2 "Публичный адрес"

if command -v tailscale >/dev/null 2>&1 && tailscale status >/dev/null 2>&1; then
  funnel="$(tailscale funnel status 2>/dev/null || true)"
  if [[ -n "$funnel" && "$funnel" != *"No serve config"* ]]; then
    ok "Funnel настроен"
    printf '%s\n' "$funnel" | sed 's/^/      /'
  else
    warn "Funnel выключен: sudo bash deploy/linux/enable-funnel.sh"
  fi
else
  warn "Tailscale не установлен или вход не выполнен: публичного адреса нет"
fi

head2 "Ресурсы"

avail="$(df -Pm "$DATA" 2>/dev/null | awk 'NR==2 {print $4}')"
if [[ -n "${avail:-}" && "$avail" -gt 500 ]]; then
  ok "свободно на диске: ${avail} МБ"
elif [[ -n "${avail:-}" ]]; then
  warn "мало места: ${avail} МБ"
fi

if [[ -r /proc/meminfo ]]; then
  total="$(awk '/MemTotal/ {printf "%d", $2 / 1024}' /proc/meminfo)"
  available="$(awk '/MemAvailable/ {printf "%d", $2 / 1024}' /proc/meminfo)"
  [[ "${available:-0}" -gt 800 ]] && ok "память: ${available} МБ свободно из ${total} МБ" || warn "память: ${available} МБ свободно из ${total} МБ"
fi

printf '\nИтог: %d FAIL, %d WARN\n' "$fails" "$warns"
if [[ "$fails" -gt 0 ]]; then
  printf 'Смотрите журнал: sudo journalctl -u %s -n 50 --no-pager\n' "$UNIT"
  exit 1
fi
