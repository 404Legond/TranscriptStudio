# Build and publish a public GitHub Release for Transcript Studio.
param([switch]$Prerelease)
$ErrorActionPreference = "Stop"
& .\build_windows.ps1
if ($LASTEXITCODE -ne 0) { throw "Build failed" }
$ver = (& .\.venv-win\Scripts\python -c "import transcriber; print(transcriber.__version__)" ).Trim()
$setup = "dist\TranscriptStudio-Setup.exe"
$hash = (Get-FileHash -Algorithm SHA256 $setup).Hash.ToLowerInvariant()
Set-Content -LiteralPath "$setup.sha256" -Value "$hash  TranscriptStudio-Setup.exe" -NoNewline
$tag = "v$ver"
$args = @("release", "create", $tag, $setup, "$setup.sha256", "--title", "Transcript Studio $ver", "--generate-notes")
if ($Prerelease) { $args += "--prerelease" }
& gh @args
if ($LASTEXITCODE -ne 0) { throw "GitHub release failed" }
Write-Host "Published $tag. Existing installs will pick it up automatically on their next launch."
