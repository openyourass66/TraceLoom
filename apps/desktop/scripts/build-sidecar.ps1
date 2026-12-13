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
$fetchSemanticModel = Join-Path $service 'fetch_semantic_model.py'
$semanticModel = Join-Path $service 'build/bge'

if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf)) {
    & $Python -m venv $environment
    if ($LASTEXITCODE -ne 0) { throw 'Unable to create the sidecar build environment.' }
}

& $venvPython -c 'import sys; raise SystemExit(not (sys.version_info[:2] == (3, 12) and sys.maxsize > 2**32))'
if ($LASTEXITCODE -ne 0) { throw 'The sidecar build requires 64-bit Python 3.12.' }

& $venvPython $fetchSemanticModel
if ($LASTEXITCODE -ne 0) { throw 'Unable to fetch the semantic model.' }

& $venvPython -m pip install --disable-pip-version-check -r $requirements
if ($LASTEXITCODE -ne 0) { throw 'Unable to install sidecar build requirements.' }

$metadata = @('--copy-metadata', 'PyInstaller')
foreach ($requirement in Get-Content -LiteralPath (Join-Path $service 'requirements.txt')) {
    if ($requirement -match '^([A-Za-z0-9_.-]+)==') {
        $metadata += @('--recursive-copy-metadata', $Matches[1])
    }
}

# Bundle the local inference runtime, but leave out model-hub and HTTP client
# modules that are only needed to download models during development.
$packaging = @(
    '--collect-binaries', 'onnxruntime',
    '--hidden-import', 'onnxruntime',
    '--hidden-import', 'tokenizers',
    '--collect-data', 'trafilatura',
    '--exclude-module', 'huggingface_hub',
    '--exclude-module', 'hf_xet',
    '--exclude-module', 'httpx2',
    '--exclude-module', 'httpcore2',
    '--exclude-module', 'requests',
    '--exclude-module', 'tqdm',
    '--exclude-module', 'fsspec',
    '--exclude-module', 'filelock',
    '--exclude-module', 'pyyaml'
)

& $venvPython -m PyInstaller --noconfirm --onedir --name zhiji-local-api `
    --distpath $output --workpath (Join-Path $work 'build') --specpath $work @metadata @packaging $entryPoint
if ($LASTEXITCODE -ne 0) { throw 'Unable to build the local API sidecar.' }

$bundle = Join-Path $output 'zhiji-local-api'
$bgeOutput = Join-Path $bundle 'bge'
New-Item -ItemType Directory -Force -Path $bgeOutput | Out-Null
foreach ($name in @('model_quantized.onnx', 'tokenizer.json')) {
    $source = Join-Path $semanticModel $name
    if (-not (Test-Path -LiteralPath $source -PathType Leaf)) {
        throw "Missing semantic model file: $source"
    }
    Copy-Item -LiteralPath $source -Destination $bgeOutput -Force
}
Copy-Item -LiteralPath (Join-Path $service 'bge-LICENSE.txt') -Destination $bgeOutput -Force

$sitePackages = Join-Path $environment 'Lib/site-packages'
$licenseOutput = Join-Path $bundle 'licenses'
New-Item -ItemType Directory -Force -Path $licenseOutput | Out-Null
Copy-Item -LiteralPath (Join-Path $sitePackages 'onnxruntime/LICENSE') `
    -Destination (Join-Path $licenseOutput 'onnxruntime-LICENSE.txt') -Force
Copy-Item -LiteralPath (Join-Path $sitePackages 'onnxruntime/ThirdPartyNotices.txt') `
    -Destination (Join-Path $licenseOutput 'onnxruntime-ThirdPartyNotices.txt') -Force

$numpyMetadata = Get-ChildItem -LiteralPath $sitePackages -Directory -Filter 'numpy-*.dist-info' | Select-Object -First 1
if ($null -eq $numpyMetadata) { throw 'Unable to locate the numpy distribution metadata.' }
$numpyLicenses = Join-Path $numpyMetadata.FullName 'licenses'
if (-not (Test-Path -LiteralPath $numpyLicenses -PathType Container)) {
    throw 'Unable to locate the numpy distribution licenses.'
}
Copy-Item -LiteralPath $numpyLicenses -Destination (Join-Path $licenseOutput 'numpy') -Recurse -Force
Copy-Item -LiteralPath (Join-Path $numpyMetadata.FullName 'METADATA') `
    -Destination (Join-Path $licenseOutput 'numpy-METADATA.txt') -Force

$tokenizersLicense = Join-Path $service 'tokenizers-LICENSE.txt'
Copy-Item -LiteralPath $tokenizersLicense -Destination (Join-Path $licenseOutput 'tokenizers-LICENSE.txt') -Force

# The tokenizers wheel does not ship a standalone LICENSE file; keep its
# distribution metadata and SBOM, which declare the Apache-2.0 license.
$tokenizersMetadata = Get-ChildItem -LiteralPath $sitePackages -Directory -Filter 'tokenizers-*.dist-info' | Select-Object -First 1
if ($null -eq $tokenizersMetadata) { throw 'Unable to locate the tokenizers distribution metadata.' }
Copy-Item -LiteralPath (Join-Path $tokenizersMetadata.FullName 'METADATA') `
    -Destination (Join-Path $licenseOutput 'tokenizers-METADATA.txt') -Force
$tokenizersSboms = Join-Path $tokenizersMetadata.FullName 'sboms'
if (Test-Path -LiteralPath $tokenizersSboms -PathType Container) {
    Copy-Item -LiteralPath $tokenizersSboms -Destination (Join-Path $licenseOutput 'tokenizers-sboms') -Recurse -Force
}

$runtime = & $venvPython -c 'import sys; print(sys.base_prefix)'
if ($LASTEXITCODE -ne 0) { throw 'Unable to locate the Python runtime license.' }
Copy-Item -LiteralPath (Join-Path $runtime 'LICENSE.txt') -Destination (Join-Path $bundle 'Python-LICENSE.txt')
