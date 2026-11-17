"""Звук от внешних сервисов: разбор файлов, ffmpeg, скачивание по ссылке.

Правила:
- WAV и сырой PCM16 читаются без внешних программ;
- сжатые форматы (MP3, OGG, WebM, M4A) читает ``ffmpeg``, если он есть в PATH;
- ссылка скачивается только с хостов из ``MAS_FETCH_ALLOW``; частные и
  служебные адреса запрещены всегда (защита от SSRF);
- размер файла ограничен ``MAS_MAX_UPLOAD_MB``.
"""

from __future__ import annotations

import ipaddress
import os
import shutil
import socket
import subprocess
from urllib.parse import urlparse

import httpx
import numpy as np

from .streaming import STREAM_RATE, pcm16_to_float

DEFAULT_MAX_UPLOAD_MB = 512


class MediaError(ValueError):
    """Файл не прочитан. Текст понятен пользователю."""


class TooLarge(MediaError):
    """Файл больше предела."""


def max_upload_bytes() -> int:
    raw = os.environ.get("MAS_MAX_UPLOAD_MB", "")
    try:
        megabytes = float(raw) if raw else DEFAULT_MAX_UPLOAD_MB
    except ValueError:
        megabytes = DEFAULT_MAX_UPLOAD_MB
    return int(max(1.0, megabytes) * 1024 * 1024)


def ffmpeg_path() -> str | None:
    return os.environ.get("MAS_FFMPEG") or shutil.which("ffmpeg")


def is_compressed(data: bytes) -> bool:
    head = data[:12]
    return (
        head[:4] == b"\x1aE\xdf\xa3"  # WebM / Matroska
        or head[:4] == b"OggS"
        or head[:3] == b"ID3"
        or head[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2")  # MP3 без ID3
        or head[4:8] == b"ftyp"  # MP4 / M4A
        or head[:4] == b"fLaC"
    )


def _samples(tag: int, bits: int, frames: bytes) -> np.ndarray:
    if bits == 8 and tag == 1:
        return (np.frombuffer(frames, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    if bits == 16 and tag == 1:
        return np.frombuffer(frames[: len(frames) - len(frames) % 2], dtype="<i2").astype(np.float32) / 32768.0
    if bits == 24 and tag == 1:
        raw = np.frombuffer(frames, dtype=np.uint8)
        raw = raw[: raw.size - raw.size % 3].reshape(-1, 3)
        values = raw[:, 0].astype(np.int32) | (raw[:, 1].astype(np.int32) << 8) | (raw[:, 2].astype(np.int32) << 16)
        values = np.where(values & 0x800000, values - 0x1000000, values)
        return values.astype(np.float32) / 8388608.0
    if bits == 32 and tag == 1:
        return np.frombuffer(frames[: len(frames) - len(frames) % 4], dtype="<i4").astype(np.float32) / 2147483648.0
    if bits == 32 and tag == 3:
        samples = np.frombuffer(frames[: len(frames) - len(frames) % 4], dtype="<f4").astype(np.float32)
        return np.clip(samples, -1.0, 1.0)
    raise MediaError(f"Неподдержанная разрядность WAV: {bits} бит, формат {tag}")


def decode_channels(data: bytes) -> tuple[np.ndarray, int]:
    """Файл → массив ``(отсчёты, каналы)`` float32 и частота.

    WAV читается сам, сжатый файл — через ffmpeg, сырой PCM16 — как моно
    16 кГц.
    """
    from .api import _wav_format  # разбор заголовка уже есть в api.py

    if not data:
        raise MediaError("Пустой файл")
    if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        try:
            tag, channels, rate, bits, frames = _wav_format(data)
        except ValueError as error:
            raise MediaError(str(error)) from error
        samples = _samples(tag, bits, frames)
        usable = samples.size - samples.size % channels
        return samples[:usable].reshape(-1, channels), rate
    if is_compressed(data):
        return _ffmpeg_decode(data)
    if len(data) % 2:
        data = data[:-1]
    return pcm16_to_float(data).reshape(-1, 1), STREAM_RATE


def _ffmpeg_decode(data: bytes) -> tuple[np.ndarray, int]:
    binary = ffmpeg_path()
    if not binary:
        raise MediaError(
            "Формат сжат (MP3, OGG, WebM, M4A). Установите ffmpeg и добавьте его в PATH "
            "или пришлите WAV или PCM16."
        )
    # Каналы сохраняются: стерео звонка можно разделить на две ноги.
    command = [binary, "-hide_banner", "-loglevel", "error", "-i", "pipe:0", "-f", "wav", "-acodec", "pcm_s16le", "-ar", str(STREAM_RATE), "pipe:1"]
    try:
        result = subprocess.run(command, input=data, capture_output=True, timeout=600, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise MediaError(f"ffmpeg не прочитал файл: {error}. Пришлите WAV или PCM16.") from error
    if result.returncode != 0 or not result.stdout:
        detail = result.stderr.decode("utf-8", "replace").strip().splitlines()[-1:] or ["неизвестная ошибка"]
        raise MediaError(f"ffmpeg не прочитал файл: {detail[0]}. Пришлите WAV или PCM16.")
    return decode_channels(_fix_pipe_wav(result.stdout))


def _fix_pipe_wav(data: bytes) -> bytes:
    """ffmpeg в трубу не знает размер и пишет 0xFFFFFFFF. Ставим настоящий."""
    if data[:4] != b"RIFF":
        return data
    index = data.find(b"data", 12)
    if index < 0:
        return data
    size = len(data) - index - 8
    fixed = bytearray(data)
    fixed[4:8] = (len(data) - 8).to_bytes(4, "little")
    fixed[index + 4 : index + 8] = size.to_bytes(4, "little")
    return bytes(fixed)


def to_mono(channels: np.ndarray) -> np.ndarray:
    if channels.ndim == 1:
        return channels.astype(np.float32, copy=False)
    if channels.shape[1] == 1:
        return channels[:, 0].astype(np.float32, copy=False)
    return channels.mean(axis=1).astype(np.float32)


# --- Скачивание по ссылке ---


def fetch_allowlist() -> set[str]:
    raw = os.environ.get("MAS_FETCH_ALLOW", "")
    return {item.strip().lower() for item in raw.split(",") if item.strip()}


def _host_matches(host: str, allow: set[str]) -> bool:
    host = host.lower()
    for item in allow:
        if item == "*" or host == item or (item.startswith(".") and host.endswith(item)):
            return True
    return False


def _public_address(host: str) -> bool:
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return False
    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        if (
            address.is_private
            or address.is_loopback
            or address.is_link_local
            or address.is_multicast
            or address.is_reserved
            or address.is_unspecified
        ):
            return False
    return True


def check_url(url: str) -> str:
    """Проверяет ссылку до скачивания. Бросает MediaError с причиной."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise MediaError("Ссылка должна начинаться с http:// или https://")
    allow = fetch_allowlist()
    if not allow:
        raise MediaError("Скачивание по ссылке выключено. Задайте MAS_FETCH_ALLOW со списком хостов.")
    if not _host_matches(parsed.hostname, allow):
        raise MediaError(f"Хост {parsed.hostname} не входит в MAS_FETCH_ALLOW")
    if os.environ.get("MAS_FETCH_ALLOW_PRIVATE", "") != "1" and not _public_address(parsed.hostname):
        raise MediaError(f"Хост {parsed.hostname} ведёт во внутреннюю сеть. Такие ссылки запрещены.")
    return url


def download(url: str, *, transport: httpx.BaseTransport | None = None, timeout: float = 120.0) -> bytes:
    """Скачивает файл с пределом размера. Редиректы проверяются заново."""
    limit = max_upload_bytes()
    current = check_url(url)
    with httpx.Client(timeout=timeout, follow_redirects=False, transport=transport) as client:
        for _ in range(5):
            with client.stream("GET", current) as response:
                if response.status_code in (301, 302, 303, 307, 308):
                    location = response.headers.get("location")
                    if not location:
                        raise MediaError("Редирект без адреса")
                    current = check_url(str(response.url.join(location)))
                    continue
                if response.status_code != 200:
                    raise MediaError(f"Сервер записи ответил HTTP {response.status_code}")
                declared = int(response.headers.get("content-length") or 0)
                if declared > limit:
                    raise TooLarge(f"Файл больше {limit // (1024 * 1024)} МБ")
                chunks: list[bytes] = []
                total = 0
                for chunk in response.iter_bytes():
                    total += len(chunk)
                    if total > limit:
                        raise TooLarge(f"Файл больше {limit // (1024 * 1024)} МБ")
                    chunks.append(chunk)
                return b"".join(chunks)
    raise MediaError("Слишком много редиректов")
