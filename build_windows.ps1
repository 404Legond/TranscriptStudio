# Build Transcript Studio on Windows (run in repo root, PowerShell).
# Produces dist\TranscriptStudio\TranscriptStudio.exe (onedir, see TranscriptStudio.spec) a portable zip and dist\TranscriptStudio-Setup.exe (Inno Setup).
# ffmpeg, deno and the speech model are NOT bundled: the app downloads and
# SHA256-verifies them on first run (transcriber\deps.py).
param([switch]$InstallTools)   # -InstallTools: allow winget to install Python 3.12 / Inno Setup if ISCC.exe is missing
# Native tools (pip, pyinstaller, winget) write progress to stderr; with "Stop", Windows PowerShell 5.1
# turns that into a terminating error when output is redirected. Use exit codes instead.
$ErrorActionPreference = "Continue"
function Test-Py312 { $null = & py -3.12 -c "1" 2>$null; return ($LASTEXITCODE -eq 0) }
if (-not (Test-Path .venv-win)) {
    $ok = $false; try { $ok = Test-Py312 } catch { $ok = $false }
    if (-not $ok) {
        if (!$InstallTools) { throw "Python 3.12 not found. Install it (winget install --id Python.Python.3.12 -e) or rerun with -InstallTools." }
        Write-Host "Installing Python 3.12 (-InstallTools): winget install --id Python.Python.3.12 -e"
        winget install --id Python.Python.3.12 -e --scope user --accept-source-agreements --accept-package-agreements
        $env:Path = [Environment]::GetEnvironmentVariable("Path","User") + ";" + [Environment]::GetEnvironmentVariable("Path","Machine")
    }
    py -3.12 -m venv .venv-win
    if ($LASTEXITCODE -ne 0) { throw "venv creation failed" }
}
.\.venv-win\Scripts\python -m pip install -r requirements.txt
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }
.\.venv-win\Scripts\python -m pytest -q
if ($LASTEXITCODE -ne 0) { throw "tests failed" }
.\.venv-win\Scripts\pyinstaller --noconfirm --clean TranscriptStudio.spec
if ($LASTEXITCODE -ne 0) { throw "pyinstaller failed" }
Compress-Archive -Force dist\TranscriptStudio dist\TranscriptStudio-portable.zip

# ---- installer (Inno Setup 6) ----
$ver = (.\.venv-win\Scripts\python -c "import transcriber; print(transcriber.__version__)").Trim()
function Find-ISCC {
    $c = Get-Command ISCC.exe -ErrorAction SilentlyContinue
    if ($c) { return $c.Source }
    foreach ($p in @("$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe", "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe")) {
        if (Test-Path $p) { return $p }
    }
    return $null
}
$iscc = Find-ISCC
if (-not $iscc) {
    if (-not $InstallTools) {
        Write-Host "Inno Setup 6 (ISCC.exe) was not found, so the installer was not built."
        Write-Host "Install it yourself with:  winget install --id JRSoftware.InnoSetup -e"
        Write-Host "or rerun this script with -InstallTools to let it run that command:  .\build_windows.ps1 -InstallTools"
        exit 1
    }
    Write-Host "Installing Inno Setup 6 (-InstallTools): winget install --id JRSoftware.InnoSetup -e"
    winget install --id JRSoftware.InnoSetup -e --accept-source-agreements --accept-package-agreements
    $iscc = Find-ISCC
    if (-not $iscc) { throw "ISCC.exe still not found. Install Inno Setup 6 from https://jrsoftware.org/isdl.php and re-run." }
}
& $iscc "/DAppVersion=$ver" installer\TranscriptStudio.iss
if ($LASTEXITCODE -ne 0) { throw "ISCC failed" }
$setup = "dist\TranscriptStudio-Setup.exe"
$hash = (Get-FileHash -Algorithm SHA256 $setup).Hash
Write-Host "Built dist\TranscriptStudio\TranscriptStudio.exe, dist\TranscriptStudio-portable.zip and $setup (v$ver)"
Write-Host "SHA256 $setup = $hash"
