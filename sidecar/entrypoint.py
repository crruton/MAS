"""Точка входа контейнера: чинит владельца тома и сбрасывает права.

Зачем это нужно. Том ``mas-data`` может быть создан раньше, другой версией
образа или командой ``docker run -v``. Тогда каталог ``/data`` принадлежит
``root``, а sidecar работает от ``mas`` (UID 10001). Без починки процесс
падает на первом же ``mkdir``:

    PermissionError: [Errno 13] Permission denied: '/data/audio'

Правила:

1. Если процесс уже не ``root`` (запуск с ``--user``), скрипт ничего не
   меняет и сразу запускает сервер. Права — забота того, кто запустил.
2. Если процесс ``root``, скрипт проверяет владельца ``/data``. Когда владелец
   неверный, каталог и всё внутри переходят к ``mas``. Это разовая работа:
   при следующем старте владелец уже верный.
3. Затем скрипт сбрасывает права до ``mas`` и запускает сервер. Сервер не
   работает от ``root`` ни одной секунды.
4. Аргументы после имени образа заменяют сервер. Это нужно для отладки:
   ``docker run --rm mas-sidecar:0.3.0 python -c "import mas_sidecar.server"``.

Скрипт не трогает файлы вне ``MAS_DATA_DIR``.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

UID = 10001
GID = 10001


def data_dir() -> Path:
    return Path(os.environ.get("MAS_DATA_DIR", "/data"))


def fix_owner(base: Path) -> None:
    """Передаёт ``base`` и всё внутри пользователю ``mas``."""
    if not base.exists():
        base.mkdir(parents=True, exist_ok=True)
    os.chown(base, UID, GID)
    for root, dirs, files in os.walk(base):
        for name in dirs + files:
            try:
                os.chown(os.path.join(root, name), UID, GID, follow_symlinks=False)
            except FileNotFoundError:
                # Файл удалили между обходом и chown: это не ошибка.
                continue


def main() -> None:
    base = data_dir()

    if os.geteuid() == 0:
        try:
            owner = base.stat().st_uid if base.exists() else None
        except OSError:
            owner = None
        if owner != UID:
            print(f"MAS: каталог {base} принадлежит {owner}, передаю {UID}", flush=True)
            fix_owner(base)
        os.setgroups([])
        os.setgid(GID)
        os.setuid(UID)

    # Аргументы после имени образа заменяют сервер. Это нужно для отладки:
    # docker run --rm mas-sidecar:0.3.0 python -c "import mas_sidecar.server".
    argv = sys.argv[1:]
    if argv:
        os.execvp(argv[0], argv)

    os.execvp(sys.executable, [sys.executable, "-m", "mas_sidecar.server"])


if __name__ == "__main__":
    main()
