# -*- mode: python ; coding: utf-8 -*-
"""Сборка sidecar через PyInstaller.

Результат — папка ``dist/mas-sidecar`` с ``mas-sidecar.exe`` и ``_internal``.
Режим one-folder выбран намеренно: one-file распаковывает сотни мегабайт
во временную папку при каждом старте, а sidecar запускается вместе с окном.

Запуск:
    cd sidecar
    python -m PyInstaller --noconfirm --clean mas-sidecar.spec
"""

import os

from PyInstaller.utils.hooks import collect_all, collect_submodules

datas = [
    ("mas_sidecar/prompts/meeting_default.md", "mas_sidecar/prompts"),
    ("mas_sidecar/web", "mas_sidecar/web"),
]
binaries = []
hiddenimports = []

# Библиотеки Visual C++ приходят из разных мест: msvcp140.dll — из колеса
# ctranslate2 (14.00), vcruntime140*.dll — из Python (14.29). В одной папке они
# несовместимы: onnxruntime падает с 0xC0000005 при загрузке GigaAM-v4.
# Берём согласованный набор из System32 и исключаем собранные копии.
_CRT_DLLS = (
    "msvcp140.dll",
    "msvcp140_1.dll",
    "msvcp140_2.dll",
    "vcruntime140.dll",
    "vcruntime140_1.dll",
    "concrt140.dll",
)
_crt_lower = {name.lower() for name in _CRT_DLLS}
_system32 = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")
_crt_binaries = [
    (os.path.join(_system32, name), ".")
    for name in _CRT_DLLS
    if os.path.exists(os.path.join(_system32, name))
]

# faster-whisper тянет CTranslate2, tokenizers, onnxruntime и huggingface_hub.
# onnx-asr подключает GigaAM-v3 и Silero VAD. Часть зависимостей подключается
# динамически, поэтому собираем пакеты целиком.
for package in (
    "onnx_asr",
    "faster_whisper",
    "ctranslate2",
    "tokenizers",
    "onnxruntime",
    "huggingface_hub",
    "av",
):
    try:
        pkg_datas, pkg_binaries, pkg_hidden = collect_all(package)
    except Exception:  # noqa: BLE001 — необязательный пакет может отсутствовать
        continue
    datas += pkg_datas
    binaries += pkg_binaries
    hiddenimports += pkg_hidden

hiddenimports += collect_submodules("uvicorn")
hiddenimports += collect_submodules("truststore")
# sentencepiece импортируется внутри функции в gigaam_v4 (токенизатор RNNT).
# Без явного указания PyInstaller его не находит и модель падает на загрузке.
hiddenimports += collect_submodules("sentencepiece")
hiddenimports += [
    "mas_sidecar.server",
    "mas_sidecar.api",
    "mas_sidecar.audiosocket",
    "mas_sidecar.streaming",
    "mas_sidecar.store",
    "mas_sidecar.notes",
    "mas_sidecar.export",
    "mas_sidecar.providers",
    "mas_sidecar.models",
    "mas_sidecar.types",
    "mas_sidecar.gigaam_v4",
]

# Убираем CRT-библиотеки, собранные из Python и колёс, и кладём системные.
binaries = [item for item in binaries if os.path.basename(item[0]).lower() not in _crt_lower]
binaries += _crt_binaries

a = Analysis(
    ["run_sidecar.py"],
    pathex=["."],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "pytest"],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="mas-sidecar",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="mas-sidecar",
)
