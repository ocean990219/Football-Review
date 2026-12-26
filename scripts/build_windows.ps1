#requires -Version 5.1
[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).ProviderPath
$python = Join-Path $root ".venv\Scripts\python.exe"
$spec = Join-Path $PSScriptRoot "football_review.spec"
$dist = Join-Path $root "dist"
$work = Join-Path $root "build"
$bundle = Join-Path $dist "FootballReview"
$internal = Join-Path $bundle "_internal"
$ffmpeg = (Get-Command ffmpeg.exe -CommandType Application | Select-Object -First 1).Source
$ffprobe = (Get-Command ffprobe.exe -CommandType Application | Select-Object -First 1).Source
if ((Split-Path $ffmpeg) -ne (Split-Path $ffprobe)) {
    throw "Use ffmpeg.exe and ffprobe.exe from the same standalone FFmpeg distribution."
}
$font = Join-Path $env:WINDIR "Fonts\NotoSansSC-VF.ttf"
if (-not (Test-Path -LiteralPath $font -PathType Leaf)) {
    throw "Install Google Noto Sans SC for all users before building. Expected: $font"
}

# PyInstaller --clean and --noconfirm must only touch this project's build outputs.
foreach ($path in @($work, $dist, $bundle, (Join-Path $work "football_review"),
                    (Join-Path $work "pyinstaller"))) {
    $absolute = [IO.Path]::GetFullPath($path)
    if (-not $absolute.StartsWith($root + "\", [StringComparison]::OrdinalIgnoreCase)) {
        throw "Unsafe output path: $absolute"
    }
    if (Test-Path -LiteralPath $absolute) {
        $item = Get-Item -LiteralPath $absolute -Force
        if (-not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw "Expected a regular build directory: $absolute"
        }
    }
}

$oldCache = $env:PYINSTALLER_CONFIG_DIR
$oldEncoder = $env:FR_FFMPEG
$oldProbe = $env:FR_FFPROBE
$oldFont = $env:FR_FONT
try {
    $env:PYINSTALLER_CONFIG_DIR = $work
    $env:FR_FFMPEG = $ffmpeg
    $env:FR_FFPROBE = $ffprobe
    $env:FR_FONT = $font
    Write-Host "Bundling $ffmpeg, $ffprobe and $font"
    & $python -m PyInstaller --clean --noconfirm --workpath $work --distpath $dist $spec
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed ($LASTEXITCODE)" }
} finally {
    $env:PYINSTALLER_CONFIG_DIR = $oldCache
    $env:FR_FFMPEG = $oldEncoder
    $env:FR_FFPROBE = $oldProbe
    $env:FR_FONT = $oldFont
}

$exe = Join-Path $bundle "FootballReview.exe"
foreach ($file in @($exe, "$internal\ffmpeg.exe", "$internal\ffprobe.exe",
                    "$internal\docs\03_SCHEMA.sql", "$internal\THIRD_PARTY_NOTICES.txt",
                    "$internal\fonts\NotoSansSC-VF.ttf", "$internal\licenses\fonts\OFL-1.1.txt",
                    "$internal\licenses\ffmpeg\LICENSE", "$internal\licenses\LGPL-3.0.txt",
                    "$internal\PySide6\plugins\multimedia\ffmpegmediaplugin.dll",
                    "$internal\PySide6\plugins\platforms\qwindows.dll",
                    "$internal\PySide6\Qt6Multimedia.dll", "$internal\sqlite3.dll")) {
    if (-not (Test-Path -LiteralPath $file -PathType Leaf) -or
        (Get-Item -LiteralPath $file).Length -eq 0) {
        throw "Missing or empty artifact: $file"
    }
}
foreach ($lib in @("avcodec", "avformat", "avutil", "swresample", "swscale")) {
    if (-not (Get-ChildItem -LiteralPath "$internal\PySide6" -Filter "$lib-*.dll" -File)) {
        throw "Missing Qt multimedia dependency: $lib"
    }
}
$sources = @{
    "$internal\docs\03_SCHEMA.sql" = Join-Path $root "docs\03_SCHEMA.sql"
    "$internal\fonts\NotoSansSC-VF.ttf" = $font
    "$internal\licenses\fonts\OFL-1.1.txt" = Join-Path $PSScriptRoot "OFL-1.1.txt"
}
foreach ($file in $sources.Keys) {
    if ((Get-FileHash -LiteralPath $sources[$file]).Hash -ne
        (Get-FileHash -LiteralPath $file).Hash) {
        throw "Bundled file differs from the source: $file"
    }
}
$files = Get-ChildItem -LiteralPath $bundle -File -Recurse
$bytes = ($files | Measure-Object -Property Length -Sum).Sum
Write-Host "Verified $exe ($($files.Count) files, $bytes bytes)"
