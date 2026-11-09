"""Точка входа для PyInstaller.

PyInstaller не умеет запускать пакет как модуль (`-m mas_sidecar.server`).
Этот файл вызывает ту же функцию ``main``, что и консольная команда
``mas-sidecar``.
"""

from mas_sidecar.server import main

if __name__ == "__main__":
    main()
