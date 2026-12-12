param([string]$Python = 'python')

$ErrorActionPreference = 'Stop'
$desktop = Split-Path -Parent $PSScriptRoot
$project = Split-Path -Parent (Split-Path -Parent $desktop)
$service = Join-Path $project 'services/local-api'
$work = Join-Path $desktop '.sidecar-build'
$environment = Join-Path $work 'venv'
$venvPython = Join-Path $environment 'Scripts/python.exe'
$output = Join-Path $desktop 'src-tauri/binaries'
$requirements = Join-Path $service 'requirements-build.txt'
$entryPoint = Join-Path $service 'main.py'

if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf)) {
    & $Python -m venv $environment
    if ($LASTEXITCODE -ne 0) { throw 'Unable to create the sidecar build environment.' }
}

& $venvPython -c 'import sys; raise SystemExit(not (sys.version_info[:2] == (3, 12) and sys.maxsize > 2**32))'
if ($LASTEXITCODE -ne 0) { throw 'The sidecar build requires 64-bit Python 3.12.' }

& $venvPython -m pip install --disable-pip-version-check -r $requirements
if ($LASTEXITCODE -ne 0) { throw 'Unable to install sidecar build requirements.' }

$metadata = @('--copy-metadata', 'PyInstaller')
foreach ($requirement in Get-Content -LiteralPath (Join-Path $service 'requirements.txt')) {
    if ($requirement -match '^([A-Za-z0-9_.-]+)==') {
        $metadata += @('--recursive-copy-metadata', $Matches[1])
    }
}

& $venvPython -m PyInstaller --noconfirm --onedir --name zhiji-local-api `
    --distpath $output --workpath (Join-Path $work 'build') --specpath $work @metadata $entryPoint
if ($LASTEXITCODE -ne 0) { throw 'Unable to build the local API sidecar.' }

$runtime = & $venvPython -c 'import sys; print(sys.base_prefix)'
if ($LASTEXITCODE -ne 0) { throw 'Unable to locate the Python runtime license.' }
Copy-Item -LiteralPath (Join-Path $runtime 'LICENSE.txt') -Destination (Join-Path $output 'zhiji-local-api/Python-LICENSE.txt')
