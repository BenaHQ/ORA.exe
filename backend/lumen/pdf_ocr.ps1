param([Parameter(Mandatory = $true)][string]$PdfPath)

$ErrorActionPreference = 'Stop'
[Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Runtime.WindowsRuntime

$ocrType = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$ocrResultType = [Windows.Media.Ocr.OcrResult, Windows.Foundation, ContentType=WindowsRuntime]
$fileType = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
$pdfType = [Windows.Data.Pdf.PdfDocument, Windows.Data.Pdf, ContentType=WindowsRuntime]
$decoderType = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$null = [Windows.Globalization.Language, Windows.Globalization, ContentType=WindowsRuntime]
$null = [Windows.Foundation.IAsyncAction, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics.Imaging, ContentType=WindowsRuntime]

# WinRT exposes operations rather than .NET tasks. Resolve the two adapters once.
$adapters = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Length -eq 1
}
$resultTask = $adapters | Where-Object {
    $_.IsGenericMethodDefinition -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
} | Select-Object -First 1
$actionTask = $adapters | Where-Object {
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncAction'
} | Select-Object -First 1

function Wait-Result($Operation, [Type]$ResultType) {
    $task = $resultTask.MakeGenericMethod($ResultType).Invoke($null, @($Operation))
    return $task.GetAwaiter().GetResult()
}

$engine = $ocrType::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) {
    $language = $ocrType::AvailableRecognizerLanguages | Select-Object -First 1
    if ($null -eq $language) { throw 'No Windows OCR language is installed.' }
    $engine = $ocrType::TryCreateFromLanguage($language)
    if ($null -eq $engine) { throw 'Windows OCR is unavailable.' }
}

$pages = ConvertFrom-Json -InputObject ([Console]::In.ReadToEnd())
$file = Wait-Result ($fileType::GetFileFromPathAsync($PdfPath)) $fileType
$pdf = Wait-Result ($pdfType::LoadFromFileAsync($file)) $pdfType
$maxDimension = [Math]::Min(2500, $ocrType::MaxImageDimension)

foreach ($number in $pages) {
    $page = $null
    $stream = $null
    $bitmap = $null
    try {
        $page = $pdf.GetPage([uint32]($number - 1))
        $stream = [Windows.Storage.Streams.InMemoryRandomAccessStream, Windows.Storage.Streams, ContentType=WindowsRuntime]::new()
        $options = [Windows.Data.Pdf.PdfPageRenderOptions, Windows.Data.Pdf, ContentType=WindowsRuntime]::new()
        $scale = [Math]::Min(3, $maxDimension / [Math]::Max($page.Size.Width, $page.Size.Height))
        $options.DestinationWidth = [uint32][Math]::Max(1, [Math]::Floor($page.Size.Width * $scale))
        $options.DestinationHeight = [uint32][Math]::Max(1, [Math]::Floor($page.Size.Height * $scale))
        $task = $actionTask.Invoke($null, @($page.RenderToStreamAsync($stream, $options)))
        $null = $task.GetAwaiter().GetResult()
        $stream.Seek(0)
        $decoder = Wait-Result ($decoderType::CreateAsync($stream)) $decoderType
        $bitmap = Wait-Result ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $result = Wait-Result ($engine.RecognizeAsync($bitmap)) $ocrResultType
        $text = ($result.Lines | ForEach-Object { $_.Text }) -join "`n"
        [Console]::WriteLine((@{ page = $number; text = $text } | ConvertTo-Json -Compress))
    } catch {
        [Console]::Error.WriteLine("OCR page ${number}: $($_.Exception.Message)")
    } finally {
        if ($null -ne $bitmap) { $bitmap.Dispose() }
        if ($null -ne $stream) { $stream.Dispose() }
        if ($null -ne $page) { $page.Dispose() }
    }
}
