param(
    [Parameter(Mandatory = $true)][string]$SourcePath,
    [Parameter(Mandatory = $true)][string]$TargetPath
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime

$fileType = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
$profileType = [Windows.Media.MediaProperties.MediaEncodingProfile, Windows.Media.MediaProperties, ContentType=WindowsRuntime]
$qualityType = [Windows.Media.MediaProperties.AudioEncodingQuality, Windows.Media.MediaProperties, ContentType=WindowsRuntime]
$pcmType = [Windows.Media.MediaProperties.AudioEncodingProperties, Windows.Media.MediaProperties, ContentType=WindowsRuntime]
$transcoderType = [Windows.Media.Transcoding.MediaTranscoder, Windows.Media.Transcoding, ContentType=WindowsRuntime]
$resultType = [Windows.Media.Transcoding.PrepareTranscodeResult, Windows.Media.Transcoding, ContentType=WindowsRuntime]

$adapters = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.IsGenericMethodDefinition -and $_.GetParameters().Length -eq 1
}
$resultTask = $adapters | Where-Object {
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
} | Select-Object -First 1
$progressTask = $adapters | Where-Object {
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncActionWithProgress`1'
} | Select-Object -First 1

function Wait-Result($Operation, [Type]$Type) {
    $task = $resultTask.MakeGenericMethod($Type).Invoke($null, @($Operation))
    return $task.GetAwaiter().GetResult()
}

$source = Wait-Result ($fileType::GetFileFromPathAsync($SourcePath)) $fileType
$target = Wait-Result ($fileType::GetFileFromPathAsync($TargetPath)) $fileType
$profile = $profileType::CreateWav($qualityType::Auto)
$profile.Audio = $pcmType::CreatePcm(16000, 1, 16)
$transcoder = $transcoderType::new()
$transcoder.AlwaysReencode = $true
$prepared = Wait-Result ($transcoder.PrepareFileTranscodeAsync($source, $target, $profile)) $resultType
if (-not $prepared.CanTranscode) { throw "Windows audio decoder: $($prepared.FailureReason)" }
$task = $progressTask.MakeGenericMethod([double]).Invoke($null, @($prepared.TranscodeAsync()))
$null = $task.GetAwaiter().GetResult()
