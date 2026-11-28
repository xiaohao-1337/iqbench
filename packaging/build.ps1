param([string]$Python)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
if (-not $Python) { $Python = Join-Path $root '.venv\Scripts\python.exe' }
$Python = (Resolve-Path -LiteralPath $Python).Path
$name = 'RKAIQWorkbench'
$dist = Join-Path $root 'dist'
$bundle = Join-Path $dist $name
$archive = Join-Path $dist "$name-win-x64.zip"
$settingsPath = Join-Path $bundle 'device.local.json'
foreach ($path in @($dist, $bundle)) {
    if (Test-Path -LiteralPath $path) {
        $item = Get-Item -LiteralPath $path -Force
        if ($item.FullName -ne $path -or $item.Attributes.HasFlag([IO.FileAttributes]::ReparsePoint)) {
            throw "Unexpected build output path: $path"
        }
    }
}
$exe = Join-Path $bundle "$name.exe"
if (Get-Process $name -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $exe }) {
    throw 'Close the workbench in dist before rebuilding.'
}
$settingsSource = if (Test-Path -LiteralPath $settingsPath -PathType Leaf) { $settingsPath } else {
    Join-Path $root 'device.local.json'
}
$settings = if (Test-Path -LiteralPath $settingsSource -PathType Leaf) { [IO.File]::ReadAllBytes($settingsSource) }

Push-Location $root
try {
    & $Python -c 'import platform,sys; sys.exit(platform.system() != "Windows" or platform.machine() != "AMD64")'
    if ($LASTEXITCODE) { throw 'Use 64-bit x86 Python on Windows to build this package.' }
    & $Python -m PyInstaller --noconfirm --workpath 'build/pyinstaller' --distpath 'dist' (Join-Path $PSScriptRoot "$name.spec")
    if ($LASTEXITCODE) { throw 'PyInstaller failed.' }

    & $Python (Join-Path $PSScriptRoot 'notices.py') $bundle
    if ($LASTEXITCODE) { throw 'Could not collect license notices.' }
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'START-HERE.txt') -Destination $bundle
    $stagingArchive = Join-Path $dist "$name-pending.zip"
    Compress-Archive -LiteralPath $bundle -DestinationPath $stagingArchive -Force
    Move-Item -LiteralPath $stagingArchive -Destination $archive -Force
    Get-Item -LiteralPath $archive
}
finally {
    Pop-Location
    # Restore workstation settings after making the portable archive.
    if ($null -ne $settings -and (Test-Path -LiteralPath $bundle -PathType Container)) {
        [IO.File]::WriteAllBytes($settingsPath, $settings)
    }
}
