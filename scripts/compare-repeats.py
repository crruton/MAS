"""Сверить повторы в выводе проверки GigaAM-v4.

Запуск:
    set "PYTHONIOENCODING=utf-8"
    python scripts/compare-repeats.py recordings/long320-ctc.txt 8

Зачем: длинный файл собран повторами одной фразы. Если модель стабильна,
каждый блок из N сегментов совпадает с первым. Скрипт печатает различия.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

SEGMENT = re.compile(r"^  \[[^\]]+\] (.*)$")


def main(argv: list[str]) -> int:
    path = Path(argv[0] if argv else "recordings/long320-ctc.txt")
    size = int(argv[1]) if len(argv) > 1 else 8

    lines = path.read_text(encoding="utf-8").splitlines()
    texts = [match.group(1) for line in lines if (match := SEGMENT.match(line))]
    blocks = [texts[index : index + size] for index in range(0, len(texts), size)]

    print(f"Файл: {path.name}, сегментов {len(texts)}, блоков {len(blocks)}")
    if not blocks:
        print("Сегментов нет")
        return 1

    base = blocks[0]
    differences = 0
    for number, block in enumerate(blocks):
        if len(block) != size:
            print(f"Блок {number}: {len(block)} сегментов вместо {size}")
            differences += 1
            continue
        for position, (expected, actual) in enumerate(zip(base, block, strict=True)):
            if expected != actual:
                print(f"Блок {number}, сегмент {position}: {actual!r} вместо {expected!r}")
                differences += 1

    print(f"Различий: {differences}")
    return 0 if differences == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
