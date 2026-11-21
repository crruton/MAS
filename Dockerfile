# MAS sidecar в контейнере.
#
# Собирает только Python-часть: HTTP API v1 и v2, расшифровка, заметки,
# хранение, события, вебхуки. Electron-оболочка остаётся на хосте: ей нужен
# микрофон и системный звук, а в контейнере Windows их нет. См. ADR 0013.
#
# Контейнер — вариант для сервера и для тех, кто не хочет ставить Python.
# Конечному пользователю Windows контейнер не нужен: там установщик. См. ADR 0007.
#
# Образ облегчён: без faster-whisper и onnx-asr. Импорт этих пакетов в
# providers.py ленивый, поэтому сервер работает. Локальная расшифровка
# доступна только на хосте. В контейнере работают облачные провайдеры,
# хранение, API v2, события и вебхуки.
#
# ffmpeg нужен media.py для сжатых форматов: MP3, OGG, WebM, M4A, FLAC.
# Он тянет около 466 МБ зависимостей Debian. Если сжатые форматы не нужны,
# соберите образ без него: docker compose build --build-arg WITH_FFMPEG=0.
# Тогда такие файлы получают ответ 415 с подсказкой.
#
# Сборка: docker compose build
# Запуск: docker compose up -d

FROM python:3.12-slim

ARG WITH_FFMPEG=1

# --no-install-recommends оставляет образ меньше: без лишних кодеков и утилит.
RUN if [ "$WITH_FFMPEG" = "1" ]; then \
        apt-get update \
        && apt-get install -y --no-install-recommends ffmpeg \
        && rm -rf /var/lib/apt/lists/*; \
    fi

WORKDIR /app

# Сначала зависимости: слой кешируется, пока не менялся файл требований.
COPY sidecar/requirements-container.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY sidecar/mas_sidecar ./mas_sidecar
COPY sidecar/entrypoint.py ./entrypoint.py

# Данные держим в томе, а не в слое образа.
ENV MAS_DATA_DIR=/data \
    MAS_HOST=0.0.0.0 \
    MAS_PORT=8765 \
    PYTHONUNBUFFERED=1 \
    PYTHONIOENCODING=utf-8

# Пользователь mas создаётся заранее, но контейнер стартует от root.
# Причина: том /data мог быть создан раньше другой версией образа и
# принадлежать root. Тогда sidecar падает на mkdir с PermissionError.
# entrypoint.py передаёт каталог пользователю mas, сбрасывает права и
# запускает сервер. Сервер от root не работает ни одной секунды.
# Если контейнер запущен с --user, entrypoint ничего не меняет.
RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin mas \
    && mkdir -p /data \
    && chown -R mas:mas /data /app

VOLUME ["/data"]

EXPOSE 8765

# Проверка живости: контейнер здоров, когда /health отвечает.
# /health открыт без ключа (ADR 0016), поэтому проверка не требует токена.
HEALTHCHECK --interval=60s --timeout=30s --start-period=60s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8765/health', timeout=25).status == 200 else 1)"

ENTRYPOINT ["python", "/app/entrypoint.py"]
