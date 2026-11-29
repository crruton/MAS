# Список установленных голосов SAPI.
#
# Запуск:
#   powershell -NoProfile -File scripts/list-voices.ps1
#
# Зачем: для проверки английской речи нужен голос en-US. Скрипт печатает
# имя и культуру каждого голоса.

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech

$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
$synth.GetInstalledVoices() | ForEach-Object {
  Write-Host ("{0} | {1}" -f $_.VoiceInfo.Name, $_.VoiceInfo.Culture.Name)
}
$synth.Dispose()
