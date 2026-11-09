# Собирает sidecar в один каталог с exe.
# Требуется Python 3.12 и зависимости sidecar.
#
# Запуск из корня репозитория:
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build-sidecar.ps1

$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$sidecarDir = Join-Path $root "sidecar"
$exe = Join-Path $sidecarDir "dist\mas-sidecar\mas-sidecar.exe"

Push-Location $sidecarDir
try {
    Write-Host "Установка PyInstaller..."
    python -m pip install --upgrade "pyinstaller>=6.10" | Out-Host

    Write-Host "Сборка sidecar..."
    python -m PyInstaller --noconfirm --clean mas-sidecar.spec | Out-Host
} finally {
    Pop-Location
}

if (-not (Test-Path $exe)) {
    throw "Сборка не создала $exe"
}

Write-Host "Готово: $exe"
