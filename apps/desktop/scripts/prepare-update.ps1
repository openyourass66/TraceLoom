param(
  [Parameter(Mandatory)][string]$Notes,
  [string]$Bundle = "$PSScriptRoot/../src-tauri/target/release/bundle/nsis"
)
$ErrorActionPreference = 'Stop'
$version = (Get-Content "$PSScriptRoot/../package.json" -Raw | ConvertFrom-Json).version
$setup = Get-Item -LiteralPath "$Bundle/知迹_${version}_x64-setup.exe"
$signature = (Get-Content -LiteralPath "$setup.sig" -Raw).Trim()
if (!$signature) { throw 'Missing updater signature' }
$name = "Zhiji_${version}_x64-setup.exe"
Copy-Item -LiteralPath $setup.FullName -Destination "$Bundle/$name"
Copy-Item -LiteralPath "$setup.sig" -Destination "$Bundle/$name.sig"
$manifest = [ordered]@{
  version = $version
  notes = Get-Content -LiteralPath $Notes -Encoding UTF8 -Raw
  pub_date = [DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')
  platforms = @{
    'windows-x86_64' = @{
      signature = $signature
      url = "https://github.com/openyourass66/TraceLoom/releases/download/v$version/$name"
    }
  }
}
[IO.File]::WriteAllText("$Bundle/latest.json", ($manifest | ConvertTo-Json -Depth 5), [Text.UTF8Encoding]::new($false))
Get-FileHash -LiteralPath "$Bundle/$name"
