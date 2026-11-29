# Синтез английской тестовой речи через Windows SAPI.
#
# Запуск:
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts/make-speech-en.ps1
#
# Результат: recordings/test-speech-en.wav, 16 кГц, моно, 16 бит.
# Зачем: GigaAM-v4 заявляет английский язык. Нужна проверка на речи.

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech

$outDir = Join-Path $PSScriptRoot '..\recordings'
$outDir = [System.IO.Path]::GetFullPath($outDir)
New-Item -ItemType Directory -Force -Path $outDir | Out-Null
$outFile = Join-Path $outDir 'test-speech-en.wav'

$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer

$english = $synth.GetInstalledVoices() |
  Where-Object { $_.VoiceInfo.Culture.Name -eq 'en-US' } |
  Select-Object -First 1
if ($english) {
  $synth.SelectVoice($english.VoiceInfo.Name)
  Write-Host "Voice: $($english.VoiceInfo.Name)"
} else {
  Write-Host 'No en-US voice found, using the default voice'
}

$synth.Rate = 0

$format = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(
  16000,
  [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,
  [System.Speech.AudioFormat.AudioChannel]::Mono
)
$synth.SetOutputToWaveFile($outFile, $format)

$text = @'
Good morning, everyone. Let us start the weekly project meeting.
First, we review the budget for the next quarter.
The budget is approved, but the schedule moves by two weeks.
Second, we need to hire two developers.
The requests are sent, and we expect an answer by Friday.
Are there any questions about the tasks? No questions, so we finish.
'@

$synth.Speak($text)
$synth.Dispose()

$info = Get-Item $outFile
Write-Host "Written $($info.FullName)"
Write-Host "Size $([math]::Round($info.Length / 1024)) KB"
