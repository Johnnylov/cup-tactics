[CmdletBinding()]
param(
    [Parameter(Mandatory)]
    [string]$OutputDirectory,
    [string]$UE4SSArchive,
    [string]$Python = "python",
    [string]$BuildDirectory
)

$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot
$output = [IO.Path]::GetFullPath($OutputDirectory)
$build = if ($BuildDirectory) { [IO.Path]::GetFullPath($BuildDirectory) } else { Join-Path $repo "build" }
$runtime = Join-Path $build "vendor/ue4ss"
New-Item -ItemType Directory -Force -Path $output,$build,"$runtime/ue4ss" | Out-Null

if (-not $UE4SSArchive) {
    $UE4SSArchive = Join-Path $build "UE4SS_v4.0.0.zip"
    if (-not (Test-Path -LiteralPath $UE4SSArchive)) {
        $uri = "https://github.com/UE4SS-RE/RE-UE4SS/releases/download/v4.0.0/UE4SS_v4.0.0.zip"
        Invoke-WebRequest -Uri $uri -OutFile $UE4SSArchive
    }
}
$expectedHash = "251ad0d1381a241750e036f5918cbf2b5d7ec58ebc608cb2dd09d459d0c81e45"
if ((Get-FileHash -LiteralPath $UE4SSArchive -Algorithm SHA256).Hash -ne $expectedHash) {
    throw "UE4SS archive SHA-256 does not match the pinned upstream release."
}

Add-Type -AssemblyName System.IO.Compression.FileSystem
$archive = [IO.Compression.ZipFile]::OpenRead((Resolve-Path -LiteralPath $UE4SSArchive).Path)
try {
    foreach ($name in @("dwmapi.dll", "ue4ss/UE4SS.dll", "ue4ss/UE4SS-settings.ini", "ue4ss/LICENSE")) {
        $file = $archive.GetEntry($name)
        if (-not $file) { throw "Missing UE4SS archive entry $name" }
        [IO.Compression.ZipFileExtensions]::ExtractToFile($file, (Join-Path $runtime $name), $true)
    }
} finally {
    $archive.Dispose()
}

$dist = Join-Path $build "dist"
& $Python -m PyInstaller --clean --noconfirm --onedir --windowed --name CupTactics `
    --workpath "$build/pyinstaller" --distpath $dist --specpath $build `
    --icon "$repo/assets/cup-tactics.ico" --add-data "$repo/assets/cup-tactics.ico;assets" `
    --add-data "$repo/bridge;bridge" --add-data "$runtime;vendor/ue4ss" "$repo/advisor.py"
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed ($LASTEXITCODE)." }

$app = Join-Path $dist "CupTactics"
Copy-Item -LiteralPath "$repo/README.md","$repo/THIRD_PARTY_NOTICES.txt","$PSScriptRoot/Install-Bridge.cmd" -Destination $app
New-Item -ItemType Directory -Path "$app/licenses" -Force | Out-Null
New-Item -ItemType Directory -Path "$app/assets" -Force | Out-Null
Copy-Item -LiteralPath "$runtime/ue4ss/LICENSE" -Destination "$app/licenses/UE4SS-MIT.txt"
Copy-Item -Path "$PSScriptRoot/licenses/*" -Destination "$app/licenses" -Recurse
Copy-Item -LiteralPath "$repo/assets/cup-tactics.png" -Destination "$app/assets"

$bundle = Join-Path $output "CupTactics-Windows-x64.zip"
Compress-Archive -LiteralPath $app -DestinationPath $bundle -Force
$hash = (Get-FileHash -LiteralPath $bundle -Algorithm SHA256).Hash.ToLowerInvariant()
Set-Content -LiteralPath "$bundle.sha256" -Value "$hash  $([IO.Path]::GetFileName($bundle))" -Encoding ascii
Write-Output $bundle
