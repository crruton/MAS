"""Следить за памятью процесса Python по имени скрипта.

Запуск:
    set "PYTHONIOENCODING=utf-8"
    python scripts/watch-memory.py check-gigaam-v4.py 60

Зачем: часовая расшифровка идёт долго. Нужно знать, растёт ли память
линейно (утечка) или держится на месте. Скрипт печатает пик RSS.
Требует psutil; без него печатает причину и выходит с кодом 2.
"""

from __future__ import annotations

import sys
import time


def main(argv: list[str]) -> int:
    marker = argv[0] if argv else "check-gigaam-v4.py"
    seconds = int(argv[1]) if len(argv) > 1 else 60

    try:
        import psutil
    except ImportError:
        print("Нужен psutil: pip install psutil")
        return 2

    peak = 0
    samples: list[tuple[float, float]] = []
    started = time.monotonic()
    while time.monotonic() - started < seconds:
        total = 0
        found = False
        for process in psutil.process_iter(["name", "cmdline", "memory_info"]):
            try:
                cmdline = process.info["cmdline"] or []
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
            if not any(marker in part for part in cmdline):
                continue
            info = process.info["memory_info"]
            if info is None:
                continue
            total += info.rss
            found = True
        if found:
            megabytes = total / (1024 * 1024)
            peak = max(peak, megabytes)
            samples.append((time.monotonic() - started, megabytes))
        time.sleep(2.0)

    if not samples:
        print(f"Процесс с {marker!r} не найден")
        return 1

    first = samples[0][1]
    last = samples[-1][1]
    print(f"Замеров: {len(samples)}, старт {first:.0f} МБ, конец {last:.0f} МБ, пик {peak:.0f} МБ")
    print(f"Рост: {last - first:+.0f} МБ")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
