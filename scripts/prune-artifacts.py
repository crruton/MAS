"""Удалить старые артефакты CI, оставив последние N.

Запуск:
    set "PYTHONIOENCODING=utf-8"
    python scripts/prune-artifacts.py [сколько_оставить]

Квота хранилища GitHub Actions на бесплатном плане — 500 МБ. Один
установщик MAS занимает около 171 МБ, поэтому три сборки уже превышают
квоту и шаг `Upload installer` падает. Скрипт удаляет самые старые
артефакты через `gh api` и печатает, сколько места освободилось.

Токен берётся из `gh auth`. Скрипт ничего не печатает, кроме имён и
размеров артефактов.
"""

from __future__ import annotations

import json
import subprocess
import sys


def gh(*args: str) -> str:
    result = subprocess.run(
        ["gh", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return result.stdout


def list_artifacts() -> list[dict]:
    raw = gh("api", "repos/crruton/MAS/actions/artifacts", "--paginate")
    # --paginate склеивает страницы: несколько JSON-объектов подряд.
    decoder = json.JSONDecoder()
    items: list[dict] = []
    pos = 0
    text = raw.strip()
    while pos < len(text):
        obj, end = decoder.raw_decode(text, pos)
        items.extend(obj.get("artifacts", []))
        pos = end
        while pos < len(text) and text[pos] in " \r\n\t":
            pos += 1
    return items


def main() -> int:
    keep = int(sys.argv[1]) if len(sys.argv) > 1 else 1
    artifacts = sorted(list_artifacts(), key=lambda item: item["created_at"])
    if len(artifacts) <= keep:
        print(f"Артефактов {len(artifacts)}, удалять нечего (оставляем {keep}).")
        return 0

    doomed = artifacts[:-keep]
    freed = 0
    for item in doomed:
        gh("api", "-X", "DELETE", f"repos/crruton/MAS/actions/artifacts/{item['id']}")
        freed += item["size_in_bytes"]
        print(f"удалён {item['id']} {item['name']} {item['size_in_bytes'] / 1048576:.1f} МБ")

    left = sum(item["size_in_bytes"] for item in artifacts[-keep:])
    print(f"Освобождено {freed / 1048576:.1f} МБ. Осталось {keep} шт, {left / 1048576:.1f} МБ.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
