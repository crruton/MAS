# Синтез тестовой речи через Windows SAPI.
#
# Зачем: тестовый тон не является речью, и VAD в faster-whisper его
# отфильтровывает. Для проверки расшифровки нужна настоящая речь.
#
# Запуск:
#   powershell -NoProfile -File scripts/make-speech.ps1
#
# Результат: recordings/test-speech.wav, 16 кГц, моно, 16 бит.

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech

$outDir = Join-Path $PSScriptRoot '..\recordings'
$outDir = [System.IO.Path]::GetFullPath($outDir)
New-Item -ItemType Directory -Force -Path $outDir | Out-Null
$outFile = Join-Path $outDir 'test-speech.wav'

$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer

# Русский голос, если установлен. Иначе остаётся голос по умолчанию.
$russian = $synth.GetInstalledVoices() |
  Where-Object { $_.VoiceInfo.Culture.Name -eq 'ru-RU' } |
  Select-Object -First 1
if ($russian) {
  $synth.SelectVoice($russian.VoiceInfo.Name)
  Write-Host "Голос: $($russian.VoiceInfo.Name)"
} else {
  Write-Host 'Русский голос не найден, используется голос по умолчанию'
}

$synth.Rate = 0

$format = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(
  16000,
  [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,
  [System.Speech.AudioFormat.AudioChannel]::Mono
)
$synth.SetOutputToWaveFile($outFile, $format)

$text = @'
Добрый день, коллеги. Начинаем планёрку по проекту.
Первым делом обсудим бюджет на следующий квартал.
Бюджет согласован, но сроки сдвигаются на две недели.
Второй вопрос — это найм двух разработчиков.
Заявки отправлены, ответ ждём до пятницы.
Есть ли вопросы по задачам? Вопросов нет, тогда заканчиваем.
'@

$synth.Speak($text)
$synth.Dispose()

$info = Get-Item $outFile
Write-Host "Записан $($info.FullName)"
Write-Host "Размер $([math]::Round($info.Length / 1024)) КБ"
