#!/usr/bin/env bash
#
# Установка MAS sidecar на Ubuntu 22.04/24.04.
#
# Запуск из корня репозитория MAS:
#   sudo bash deploy/linux/install.sh
#
# Скрипт можно запускать повторно. Он обновляет код, зависимости и службу.
# Данные и токен при повторном запуске не меняются.

set -euo pipefail

SERVICE="mas-sidecar"
RUN_USER="mas"
APP_DIR="/opt/mas/app"
VENV_DIR="/opt/mas/venv"
DATA_DIR="/var/lib/mas"
CONF_DIR="/etc/mas"
ENV_FILE="${CONF_DIR}/mas.env"
UNIT_FILE="/etc/systemd/system/${SERVICE}.service"

log() { printf '==> %s\n' "$*"; }
die() { printf 'Ошибка: %s\n' "$*" >&2; exit 1; }

# --- Проверки ---------------------------------------------------------------

[[ ${EUID} -eq 0 ]] || die "нужны права root: sudo bash deploy/linux/install.sh"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC_DIR="$(cd "${SCRIPT_DIR}/../.." && pwd)"

[[ -f "${SRC_DIR}/sidecar/requirements.txt" ]] \
  || die "не найден sidecar/requirements.txt. Запустите скрипт из репозитория MAS."
[[ -f "${SCRIPT_DIR}/mas-sidecar.service" ]] \
  || die "не найден mas-sidecar.service рядом со скриптом."

pick_python() {
  local candidate
  for candidate in python3.13 python3.12 python3; do
    command -v "${candidate}" >/dev/null 2>&1 || continue
    if "${candidate}" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)' 2>/dev/null; then
      printf '%s\n' "${candidate}"
      return 0
    fi
  done
  return 1
}

# --- Системные пакеты -------------------------------------------------------

log "Устанавливаю системные пакеты"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
# libgomp1 нужен onnxruntime и CTranslate2.
apt-get install -y -qq python3-venv libgomp1 ca-certificates curl

PYTHON_BIN="$(pick_python)" || true
if [[ -z "${PYTHON_BIN}" ]]; then
  printf '%s\n' \
    "Ошибка: нужен Python 3.12 или новее." \
    "Ubuntu 24.04: sudo apt install python3.12 python3.12-venv" \
    "Ubuntu 22.04: sudo add-apt-repository ppa:deadsnakes/ppa && sudo apt install python3.12 python3.12-venv" \
    >&2
  exit 1
fi
"${PYTHON_BIN}" -c 'import venv' 2>/dev/null || die "${PYTHON_BIN} не умеет venv. Установите пакет ${PYTHON_BIN}-venv."
log "Python: $("${PYTHON_BIN}" -c 'import sys; print(sys.version.split()[0])')"

# --- Пользователь и каталоги ------------------------------------------------

if ! id -u "${RUN_USER}" >/dev/null 2>&1; then
  log "Создаю системного пользователя ${RUN_USER}"
  useradd --system --home-dir "${DATA_DIR}" --shell /usr/sbin/nologin "${RUN_USER}"
fi
install -d -o "${RUN_USER}" -g "${RUN_USER}" -m 0750 "${DATA_DIR}"
install -d -o "${RUN_USER}" -g "${RUN_USER}" -m 0750 "${DATA_DIR}/.cache"
install -d -o root -g root -m 0755 /opt/mas

# --- Код --------------------------------------------------------------------

log "Копирую sidecar в ${APP_DIR}"
rm -rf "${APP_DIR}"
install -d -o root -g root -m 0755 "${APP_DIR}"
tar -C "${SRC_DIR}/sidecar" \
  --exclude='__pycache__' --exclude='*.pyc' --exclude='.venv' \
  --exclude='dist' --exclude='build' --exclude='.pytest_cache' \
  -cf - . | tar -C "${APP_DIR}" -xf -
# Архив мог прийти из Windows с правами 777. Службе нужны только чтение и запуск.
chmod -R u=rwX,go=rX "${APP_DIR}"

# --- Зависимости ------------------------------------------------------------

log "Создаю виртуальное окружение"
rm -rf "${VENV_DIR}"
"${PYTHON_BIN}" -m venv "${VENV_DIR}"
"${VENV_DIR}/bin/python" -m pip install --quiet --upgrade pip wheel

log "Ставлю зависимости Python. Первый запуск занимает несколько минут."
"${VENV_DIR}/bin/python" -m pip install --quiet -r "${APP_DIR}/requirements.txt"

# --- Настройки и служба -----------------------------------------------------

install -d -o root -g root -m 0755 "${CONF_DIR}"
if [[ -f "${ENV_FILE}" ]]; then
  log "Файл ${ENV_FILE} уже есть. Не меняю."
else
  install -m 0600 -o root -g root "${SCRIPT_DIR}/mas.env.example" "${ENV_FILE}"
  # Потоки не должны превышать число ядер: лишние потоки замедляют модель.
  CORES="$(nproc)"
  [[ "${CORES}" -ge 1 ]] || CORES=1
  THREADS=$(( CORES < 4 ? CORES : 4 ))
  sed -i "s/^MAS_ASR_THREADS=.*/MAS_ASR_THREADS=${THREADS}/" "${ENV_FILE}"
  log "Создан ${ENV_FILE}. Потоки расшифровки: ${THREADS}."
fi

log "Ставлю службу ${SERVICE}"
install -m 0644 -o root -g root "${SCRIPT_DIR}/${SERVICE}.service" "${UNIT_FILE}"
systemctl daemon-reload
systemctl enable "${SERVICE}" >/dev/null
systemctl restart "${SERVICE}"

# --- Проверка ---------------------------------------------------------------

PORT="$(sed -n 's/^MAS_PORT=//p' "${ENV_FILE}" | tail -n 1)"
PORT="${PORT:-8765}"
TOKEN_FILE="${DATA_DIR}/api-token"

log "Жду ответ API на 127.0.0.1:${PORT} (до 90 с)"
READY=0
for _ in $(seq 1 90); do
  if [[ -f "${TOKEN_FILE}" ]] && curl -fsS \
      -H "Authorization: Bearer $(cat "${TOKEN_FILE}")" \
      "http://127.0.0.1:${PORT}/api/v1/health" >/dev/null 2>&1; then
    READY=1
    break
  fi
  sleep 1
done

if [[ ${READY} -ne 1 ]]; then
  printf 'Ошибка: API не ответил. Журнал:\n' >&2
  systemctl --no-pager --lines=40 status "${SERVICE}" >&2 || true
  journalctl -u "${SERVICE}" --no-pager --lines=40 >&2 || true
  exit 1
fi
log "Sidecar отвечает"

# Модель грузится в фоне после открытия порта. Проверяем, успела ли.
if journalctl -u "${SERVICE}" --no-pager 2>/dev/null | grep -q 'MODEL='; then
  log "Модель загружена"
else
  log "Модель ещё прогревается. Это нормально: первый запуск скачивает 215 МБ."
fi

cat <<EOF

Готово.

Служба:    sudo systemctl status ${SERVICE}
Журнал:    sudo journalctl -u ${SERVICE} -f
Данные:    ${DATA_DIR}
Токен:     ${TOKEN_FILE} (права 0600, владелец ${RUN_USER})
Проверка:  sudo curl -H "Authorization: Bearer \$(sudo cat ${TOKEN_FILE})" http://127.0.0.1:${PORT}/api/v1/health
Туннель:   ssh -N -L ${PORT}:127.0.0.1:${PORT} <пользователь>@<адрес-вм>

Модель GigaAM скачивается при первом прогреве: около 215 МБ.
Первый прогрев идёт в фоне. /health отвечает сразу.
EOF
