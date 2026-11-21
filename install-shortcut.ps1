# Создаёт ярлык MAS на рабочем столе.
#
# Запуск: powershell -NoProfile -ExecutionPolicy Bypass -File install-shortcut.ps1
# Параметры:
#   -Target  путь к exe или к папке проекта (по умолчанию — папка проекта)
#   -Name    имя ярлыка (по умолчанию MAS)
#
# Скрипт не требует прав администратора: ярлык создаётся в профиле пользователя.

param(
  [string]$Target = "",
  [string]$Name = "MAS"
)

$ErrorActionPreference = "Stop"

$projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$desktop = [Environment]::GetFolderPath("Desktop")

if ([string]::IsNullOrWhiteSpace($Target)) {
  # Ищем собранный exe, иначе запускаем через electron из node_modules.
  $portable = Get-ChildItem -Path (Join-Path $projectRoot "release") -Filter "MAS-*-portable.exe" -ErrorAction SilentlyContinue |
    Sort-Object LastWriteTime -Descending |
    Select-Object -First 1
  $installed = Join-Path $env:LOCALAPPDATA "Programs\MAS\MAS.exe"

  if ($portable) {
    $Target = $portable.FullName
  } elseif (Test-Path $installed) {
    $Target = $installed
  } else {
    $electron = Join-Path $projectRoot "node_modules\electron\dist\electron.exe"
    if (-not (Test-Path $electron)) {
      throw "Не найден ни собранный MAS, ни electron. Соберите exe: npm.cmd run build"
    }
    $Target = $electron
  }
}

if (-not (Test-Path $Target)) {
  throw "Цель ярлыка не найдена: $Target"
}

$icon = Join-Path $projectRoot "assets\icon.ico"
$shortcutPath = Join-Path $desktop "$Name.lnk"

$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($shortcutPath)
$shortcut.TargetPath = $Target
$shortcut.WorkingDirectory = $projectRoot
$shortcut.Description = "MAS — запись, расшифровка, заметки"
if (Test-Path $icon) {
  $shortcut.IconLocation = $icon
}
$shortcut.Save()

Write-Host "Ярлык создан: $shortcutPath"
Write-Host "Цель: $Target"
