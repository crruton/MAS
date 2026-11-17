#!/usr/bin/env bash
# Отправляет запись звонка Asterisk в MAS (API v2). Рецепт A, docs/TELEPHONY.md.
#
# Вызывает MixMonitor после завершения звонка:
#   mas-upload.sh <uniqueid> <direction> <from> <to>
#
# Настройки — в /etc/mas/telephony.env:
#   MAS_URL=http://127.0.0.1:8765
#   MAS_KEY=mas_...           # ключ с правом recordings:write
#   MAS_SPOOL=/var/spool/asterisk/mas
#   MAS_KEEP_FILES=0          # 1 — не удалять WAV после отправки
#
# Idempotency-Key = uniqueid: повтор не создаёт вторую запись.

set -uo pipefail

[[ -f /etc/mas/telephony.env ]] && source /etc/mas/telephony.env
MAS_URL="${MAS_URL:-http://127.0.0.1:8765}"
MAS_SPOOL="${MAS_SPOOL:-/var/spool/asterisk/mas}"
ID="${1:?uniqueid}"
DIRECTION="${2:-inbound}"
FROM="${3:-}"
TO="${4:-}"
LOG="${MAS_SPOOL:?}/upload.log"

say() { printf '%s %s %s\n' "$(date -Is)" "$ID" "$*" >> "$LOG"; }

if [[ -z "${MAS_KEY:-}" ]]; then
  say "MAS_KEY не задан"
  exit 1
fi

operator="${MAS_SPOOL:?}/${ID:?}-operator.wav"
client="${MAS_SPOOL:?}/${ID:?}-client.wav"
args=()
[[ -s "$operator" ]] && args+=(-F "mic=@${operator};type=audio/wav")
[[ -s "$client" ]] && args+=(-F "system=@${client};type=audio/wav")
if [[ ${#args[@]} -eq 0 ]]; then
  say "файлов нет"
  exit 1
fi

metadata=$(printf '{"direction":"%s","from":"%s","to":"%s","pbx":"asterisk"}' "$DIRECTION" "$FROM" "$TO")
who="$FROM"; [[ "$DIRECTION" == "outbound" ]] && who="$TO"

for attempt in 1 2 3 4 5; do
  code=$(curl -sS -o "${MAS_SPOOL:?}/${ID:?}.response" -w '%{http_code}' --max-time 300 \
    -H "Authorization: Bearer ${MAS_KEY}" \
    -H "Idempotency-Key: asterisk-${ID}" \
    -F "source=telephony" \
    -F "external_id=asterisk-${ID}" \
    -F "title=Звонок ${who}" \
    -F "metadata=${metadata}" \
    -F 'speakers={"mic":"Оператор","system":"Клиент"}' \
    "${args[@]}" \
    "${MAS_URL}/api/v2/recordings" || echo 000)
  if [[ "$code" == "202" ]]; then
    say "отправлено"
    if [[ "${MAS_KEEP_FILES:-0}" != "1" ]]; then
      rm -f -- "${MAS_SPOOL:?}/${ID:?}-operator.wav" "${MAS_SPOOL:?}/${ID:?}-client.wav" \
        "${MAS_SPOOL:?}/${ID:?}.wav" "${MAS_SPOOL:?}/${ID:?}.response"
    fi
    exit 0
  fi
  say "попытка ${attempt}: HTTP ${code}"
  # 4xx не исправится повтором, кроме 409 и 429.
  if [[ "$code" =~ ^4 && "$code" != "409" && "$code" != "429" ]]; then
    exit 1
  fi
  sleep $((attempt * 30))
done
exit 1
