# Собирает sidecar и установщик Windows.
#
# Запуск из корня репозитория:
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build-installer.ps1
#
# Результат: release\MAS-<версия>-setup.exe

$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$exe = Join-Path $root "sidecar\dist\mas-sidecar\mas-sidecar.exe"

if (-not (Test-Path $exe)) {
    Write-Host "Sidecar ещё не собран. Запускаю сборку sidecar."
    & (Join-Path $PSScriptRoot "build-sidecar.ps1")
}

Push-Location $root
try {
    if (-not (Test-Path (Join-Path $root "node_modules"))) {
        Write-Host "Установка npm-зависимостей..."
        npm.cmd install | Out-Host
    }

    Write-Host "Сборка установщика..."
    npm.cmd run build:app | Out-Host
} finally {
    Pop-Location
}

$setup = Get-ChildItem (Join-Path $root "release") -Filter "MAS-*-setup.exe" |
    Sort-Object LastWriteTime -Descending |
    Select-Object -First 1

if (-not $setup) {
    throw "Установщик не найден в release\"
}

Write-Host "Готово: $($setup.FullName)"
