"""AudioSocket: приём звука звонка по TCP от АТС на Asterisk.

Протокол простой: 3 байта заголовка (тип + длина big-endian), затем payload.
Тип ``0x01`` несёт UUID потока, типы ``0x10``–``0x18`` — PCM разной частоты,
``0x00`` закрывает соединение, ``0x03`` — DTMF (игнорируем), ``0xff`` — ошибка.
Старые версии Asterisk шлют ``0x02`` (8 кГц).

Правило безопасности: сервер по умолчанию слушает только 127.0.0.1. В
протоколе нет аутентификации, поэтому наружу порт открывать нельзя. Список
``MAS_AUDIOSOCKET_ALLOW`` ограничивает UUID, которые принимает сервер.

Правило данных: каждый сокет — один канал одной записи. Две ноги звонка дают
два сокета и два канала, поэтому диаризация не нужна.
"""

from __future__ import annotations

import asyncio
import os
import threading
import time
from collections.abc import Iterable

import numpy as np

from .api import ProviderPool
from .models import DEFAULT_MODEL_ID
from .providers import AsrError
from .store import ChannelWriter, Store
from .streaming import STREAM_RATE, StreamSession, pcm16_to_float, resample

# Тип фрейма → частота дискретизации.
FRAME_RATES: dict[int, int] = {
    0x02: 8000,  # legacy Asterisk 18–21
    0x10: 8000,
    0x11: 12000,
    0x12: 16000,
    0x13: 24000,
    0x14: 32000,
    0x15: 44100,
    0x16: 48000,
    0x17: 96000,
    0x18: 192000,
}

TYPE_HANGUP = 0x00
TYPE_UUID = 0x01
TYPE_DTMF = 0x03
TYPE_ERROR = 0xFF


def _allowed_prefixes() -> tuple[str, ...]:
    raw = os.environ.get("MAS_AUDIOSOCKET_ALLOW", "")
    return tuple(part.strip().lower() for part in raw.split(",") if part.strip())


class AudioSocketServer:
    """TCP-сервер AudioSocket в отдельном потоке.

    ``start`` возвращает фактический порт: если заданный занят, берётся
    следующий свободный. ``close`` останавливает сервер и закрывает сокет.
    """

    def __init__(
        self,
        store: Store,
        pool: ProviderPool,
        model_id: str = DEFAULT_MODEL_ID,
        channel: str = "system",
        host: str = "127.0.0.1",
        port: int = 9092,
        idle_timeout: float = 120.0,
        window_seconds: float = 4.0,
        calls=None,
    ) -> None:
        # Менеджер звонков API v2: UUID зарегистрированной ноги пишет звук в
        # канал своей записи (ADR 0018). Без менеджера — старое поведение.
        self.calls = calls
        self.store = store
        self.pool = pool
        self.model_id = model_id
        self.channel = "mic" if channel == "mic" else "system"
        self.host = host
        self.port = port
        self.idle_timeout = idle_timeout
        self.window_seconds = window_seconds
        self.allow = _allowed_prefixes()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._server: asyncio.AbstractServer | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._start_error: str | None = None
        self.connections = 0

    # --- Управление ---

    @property
    def url(self) -> str | None:
        return f"tcp://{self.host}:{self.port}" if self.port else None

    def start(self) -> int:
        """Запускает сервер и возвращает порт. Бросает OSError при сбое."""
        if self._thread is not None:
            return self.port

        def run() -> None:
            loop = asyncio.new_event_loop()
            self._loop = loop
            asyncio.set_event_loop(loop)
            try:
                loop.run_until_complete(self._serve())
                self._ready.set()
                loop.run_forever()
            except Exception as error:  # noqa: BLE001 — ошибку отдаём в start()
                self._start_error = str(error)
                self._ready.set()
            finally:
                try:
                    loop.close()
                except Exception:  # noqa: BLE001
                    pass

        self._thread = threading.Thread(target=run, name="mas-audiosocket", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=10.0)
        if self._start_error:
            raise OSError(self._start_error)
        return self.port

    async def _serve(self) -> None:
        last_error: Exception | None = None
        for offset in range(0, 20):
            candidate = 0 if self.port == 0 else self.port + offset
            try:
                self._server = await asyncio.start_server(
                    self._handle,
                    host=self.host,
                    port=candidate,
                )
                self.port = int(self._server.sockets[0].getsockname()[1])
                return
            except OSError as error:
                last_error = error
                continue
        raise OSError(f"Не удалось занять порт AudioSocket: {last_error}")

    def close(self) -> None:
        loop = self._loop
        if loop is None:
            return
        def stop() -> None:
            if self._server is not None:
                self._server.close()
            loop.stop()

        try:
            loop.call_soon_threadsafe(stop)
        except RuntimeError:
            pass
        self._thread = None
        self._loop = None

    # --- Обработка соединения ---

    def _uuid_allowed(self, value: str) -> bool:
        if not self.allow:
            return True
        return any(value.startswith(prefix) for prefix in self.allow)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        recording_id: str | None = None
        audio_writer: ChannelWriter | None = None
        session: StreamSession | None = None
        uuid_hex = ""
        rate = 0
        segments_written = 0
        started = time.monotonic()

        try:
            while True:
                header = await asyncio.wait_for(reader.readexactly(3), timeout=self.idle_timeout)
                kind = header[0]
                length = int.from_bytes(header[1:3], "big")
                payload = await asyncio.wait_for(reader.readexactly(length), timeout=self.idle_timeout) if length else b""

                if kind == TYPE_HANGUP:
                    break
                if kind == TYPE_ERROR:
                    break
                if kind == TYPE_UUID:
                    if len(payload) != 16:
                        break
                    uuid_hex = payload.hex()
                    if self.calls is not None:
                        leg = await asyncio.to_thread(self.calls.leg_by_uuid, uuid_hex)
                        if leg is not None:
                            await self._handle_call_leg(reader, leg)
                            return
                    if not self._uuid_allowed(uuid_hex):
                        break
                    continue
                if kind == TYPE_DTMF:
                    continue

                frame_rate = FRAME_RATES.get(kind)
                if frame_rate is None or not payload:
                    continue
                rate = frame_rate

                if session is None:
                    recording_id, audio_writer, session = await asyncio.to_thread(
                        self._open_stream, uuid_hex, rate
                    )
                    if session is None:
                        break

                samples = pcm16_to_float(payload)
                prepared = resample(samples, frame_rate, STREAM_RATE)
                audio_writer.write(prepared)  # type: ignore[union-attr]
                self.pool.touch()
                produced = await asyncio.to_thread(session.feed, prepared)
                if produced:
                    segments_written += await asyncio.to_thread(
                        self._save_segments, recording_id, produced
                    )
        except (asyncio.IncompleteReadError, asyncio.TimeoutError, ConnectionError):
            # Обрыв или тишина в сокете: завершаем штатно.
            pass
        finally:
            try:
                if session is not None:
                    tail = await asyncio.to_thread(session.flush)
                    if tail and recording_id:
                        segments_written += await asyncio.to_thread(
                            self._save_segments, recording_id, tail
                        )
            except Exception:  # noqa: BLE001 — завершение не должно шуметь
                pass
            try:
                if recording_id and audio_writer is not None:
                    await asyncio.to_thread(
                        self._close_stream, recording_id, audio_writer, started
                    )
            except Exception:  # noqa: BLE001
                pass
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:  # noqa: BLE001
                pass
            if session is not None:
                self.pool.unlease()
            self.pool.touch()

    async def _handle_call_leg(self, reader: asyncio.StreamReader, leg: dict) -> None:
        """Звук ноги зарегистрированного звонка. Живой текст не нужен:
        итог даёт расшифровка всей записи после завершения звонка."""
        from .calls import CallError

        recording_id = leg["recording_id"]
        try:
            channel = await asyncio.to_thread(self.calls.open_leg, recording_id, leg["leg"])
        except CallError as error:
            print(f"MAS AudioSocket: нога {leg['leg']} отклонена: {error.detail}", flush=True)
            return
        try:
            while True:
                header = await asyncio.wait_for(reader.readexactly(3), timeout=self.idle_timeout)
                kind = header[0]
                length = int.from_bytes(header[1:3], "big")
                payload = await asyncio.wait_for(reader.readexactly(length), timeout=self.idle_timeout) if length else b""
                if kind in (TYPE_HANGUP, TYPE_ERROR):
                    break
                frame_rate = FRAME_RATES.get(kind)
                if frame_rate is None or not payload:
                    continue
                samples = resample(pcm16_to_float(payload), frame_rate, STREAM_RATE)
                self.calls.write(recording_id, channel, samples)
        except (asyncio.IncompleteReadError, asyncio.TimeoutError, ConnectionError):
            pass
        finally:
            await asyncio.to_thread(self.calls.close_leg, recording_id, leg["leg"])

    def _open_stream(self, uuid_hex: str, rate: int) -> tuple[str | None, ChannelWriter | None, StreamSession | None]:
        """Создаёт запись, писатель канала и сессию. Ошибка модели закрывает поток."""
        try:
            provider, _spec = self.pool.acquire(self.model_id)
        except (KeyError, AsrError) as error:
            print(f"MAS AudioSocket: модель недоступна: {error}", flush=True)
            return None, None, None

        short = (uuid_hex or "unknown")[:8]
        recording = self.store.create_recording(f"Звонок {short}", self.model_id)
        audio_writer = self.store.open_audio_writer(recording.id, self.channel, STREAM_RATE)
        session = StreamSession(
            self.pool.locked(provider),
            channel=self.channel,  # type: ignore[arg-type]
            sample_rate=STREAM_RATE,
            window_seconds=self.window_seconds,
            hop_seconds=self.window_seconds,
        )
        # Аренда держит модель до конца звонка: смена модели во время
        # разговора и выгрузка по простою недопустимы.
        self.pool.lease()
        self.store.set_status(recording.id, "recording")
        return recording.id, audio_writer, session

    def _save_segments(self, recording_id: str, produced: Iterable) -> int:
        segments = [item.to_asr() for item in produced if getattr(item, "text", "").strip()]
        if not segments:
            return 0
        return self.store.add_segments(recording_id, segments)

    def _close_stream(self, recording_id: str, audio_writer: ChannelWriter, started: float) -> None:
        info = audio_writer.info()
        audio_writer.close()
        elapsed = max(info.duration, time.monotonic() - started)
        self.store.set_duration(recording_id, info.duration)
        self.store.set_channels(
            recording_id,
            {
                self.channel: {
                    "samples": info.samples,
                    "seconds": info.duration,
                    "rms_dbfs": round(info.rms_dbfs, 1),
                }
            },
        )
        self.store.set_status(recording_id, "done")
        print(
            f"MAS AudioSocket: запись {recording_id} закрыта, "
            f"{info.duration:.1f} с, канал {self.channel}, прошло {elapsed:.1f} с",
            flush=True,
        )


def env_port(default: int = 9092) -> int:
    raw = os.environ.get("MAS_AUDIOSOCKET_PORT")
    if raw:
        try:
            return int(raw)
        except ValueError:
            pass
    return default


def env_enabled() -> bool:
    """AudioSocket выключен только явным ``MAS_AUDIOSOCKET=off``."""
    return os.environ.get("MAS_AUDIOSOCKET", "on").strip().lower() not in {"off", "0", "false", "no"}
