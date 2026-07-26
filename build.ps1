<#
    Builds Slice Rush into a distributable Windows folder under dist\SliceRush\.

    Usage:
        .\build.ps1              # console visible (good for debugging)
        .\build.ps1 -Windowed    # no console window (booth / release build)

    The result is dist\SliceRush\ containing SliceRush.exe plus config\ and
    assets\ as real sibling folders — the game reads AND writes these at
    runtime, so they must stay loose on disk. A second copy of both is frozen
    inside the exe (--add-data) purely as a recovery source: if the folders are
    missing, or the game was installed somewhere unwritable like Program Files,
    startup re-seeds them (to %LOCALAPPDATA%\SliceRush when needed). That is
    what lets the build run on a Windows machine that has never seen Python,
    this repo, or the internet.

    Zip dist\SliceRush\ to distribute.
#>
param(
    [switch]$Windowed
)

$ErrorActionPreference = "Stop"
$py = ".\venv\Scripts\python.exe"

Write-Host "==> Ensuring assets are present (sprites, sounds, hand model)" -ForegroundColor Cyan
& $py -m src.tools.prepare_assets
if ($LASTEXITCODE -ne 0) { throw "asset preparation failed" }

Write-Host "==> Cleaning previous build" -ForegroundColor Cyan
Remove-Item -Recurse -Force build, dist -ErrorAction SilentlyContinue

$pyiArgs = @(
    "-m", "PyInstaller",
    "--noconfirm",
    "--name", "SliceRush",
    "--onedir",
    "--collect-all", "mediapipe",
    "--collect-all", "cv2",
    "--add-data", "assets;assets",
    "--add-data", "config;config"
)
if ($Windowed) { $pyiArgs += "--windowed" }
$pyiArgs += "run_game.py"

Write-Host "==> Running PyInstaller" -ForegroundColor Cyan
& $py @pyiArgs
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }

$out = "dist\SliceRush"
Write-Host "==> Copying runtime folders next to the exe" -ForegroundColor Cyan
Copy-Item -Recurse -Force config $out\config
Copy-Item -Recurse -Force assets $out\assets

Write-Host "==> Build complete: $out\SliceRush.exe" -ForegroundColor Green
