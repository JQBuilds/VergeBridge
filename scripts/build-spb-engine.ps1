[CmdletBinding()]
param([string]$Python = $env:SPB_PYTHON)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$cargoBin = Join-Path $env:USERPROFILE '.cargo\bin'
$env:Path = "$cargoBin;$env:Path"
$rustVersion = rustc -vV
if ($LASTEXITCODE -ne 0) { throw 'rustc -vV failed' }
$hostLine = $rustVersion | Where-Object { $_ -like 'host: *' }
if (-not $hostLine) { throw 'Could not determine the Rust host target' }
$triple = $hostLine.Substring(6)

$pythonArgs = @()
if (-not $Python) {
    if (Get-Command py -ErrorAction SilentlyContinue) {
        $Python = 'py'
        $pythonArgs = @('-3.12')
    } else {
        $Python = 'python'
    }
}
$build = Join-Path $root 'target/spb-engine'
$dist = Join-Path $build 'dist'
$work = Join-Path $build 'work'
& $Python @pythonArgs -m PyInstaller --clean --noconfirm --distpath $dist --workpath $work (Join-Path $root 'spb-engine/spb_engine.spec')
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller failed' }

$destination = Join-Path $root 'src-tauri/sidecar'
New-Item -ItemType Directory -Force -Path $destination | Out-Null
$binary = Join-Path $destination "spb-engine-$triple.exe"
Copy-Item -LiteralPath (Join-Path $dist 'spb-engine.exe') -Destination $binary -Force
Get-Item -LiteralPath $binary | Select-Object FullName, Length
