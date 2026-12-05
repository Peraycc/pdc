$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$gameDir = if ($env:TRICKY_GAME_DIR) { $env:TRICKY_GAME_DIR } else { 'C:\Program Files (x86)\Steam\steamapps\common\Tricky Towers' }
$managed = Join-Path $gameDir 'TrickyTowers_Data\Managed'
$bepCore = Join-Path $gameDir 'BepInEx\core'
$csc = 'C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe'

if (!(Test-Path $csc)) { throw "csc.exe not found: $csc" }
if (!(Test-Path $managed)) { throw "Tricky Towers Managed dir not found: $managed" }

$distDir = Join-Path $root 'dist'
New-Item -ItemType Directory -Force -Path $distDir | Out-Null
$outDll = Join-Path $distDir 'PurBridge.dll'

$refs = @(
  (Join-Path $managed 'mscorlib.dll'),
  (Join-Path $managed 'System.dll'),
  (Join-Path $managed 'System.Core.dll'),
  (Join-Path $managed 'UnityEngine.dll'),
  (Join-Path $managed 'UnityEngine.UI.dll'),
  (Join-Path $managed 'UnityEngine.Networking.dll'),
  (Join-Path $managed 'Assembly-CSharp.dll'),
  (Join-Path $managed 'Assembly-CSharp-firstpass.dll'),
  (Join-Path $managed 'DOTween.dll'),
  (Join-Path $bepCore 'BepInEx.dll'),
  (Join-Path $bepCore '0Harmony.dll')
)

$resArgs = New-Object System.Collections.Generic.List[string]
$seenRes = New-Object System.Collections.Generic.HashSet[string]

$barrelPng = Join-Path $root 'src\barrel.png'
if (Test-Path $barrelPng) {
  $seenRes.Add('barrel.png') | Out-Null
  $resArgs.Add("/resource:`"$barrelPng`",barrel.png")
}

Get-ChildItem -Path (Join-Path $root 'src\art') -Filter '*.png' -File | ForEach-Object {
  if ($seenRes.Add($_.Name)) {
    $resArgs.Add("/resource:`"$($_.FullName)`",$($_.Name)")
  }
}

Get-ChildItem -Path (Join-Path $root 'res\pur03') -File | ForEach-Object {
  $id = 'pur03/' + $_.Name
  if ($seenRes.Add($id)) {
    $resArgs.Add("/resource:`"$($_.FullName)`",$id")
  }
}

$csFiles = Get-ChildItem -Path (Join-Path $root 'src') -Filter '*.cs' -File | Sort-Object Name | ForEach-Object { "`"$($_.FullName)`"" }

$rsp = Join-Path $distDir 'build.rsp'
$lines = @(
  '/target:library',
  '/nostdlib',
  '/optimize+',
  '/utf8output',
  "/out:`"$outDll`""
) + ($refs | ForEach-Object { "/r:`"$_`"" }) + $resArgs + $csFiles

[System.IO.File]::WriteAllLines($rsp, $lines, [System.Text.Encoding]::UTF8)

& $csc /noconfig "@$rsp"
if ($LASTEXITCODE -ne 0) { throw "csc failed with code $LASTEXITCODE" }

$testExe = Join-Path $distDir 'PlannerTests.exe'
& $csc /nologo /optimize+ /utf8output "/out:$testExe" (Join-Path $root 'tests\PlannerTests.cs') (Join-Path $root 'src\Planner.cs') (Join-Path $root 'src\Structure.cs')
if ($LASTEXITCODE -ne 0) { throw "PlannerTests compile failed with code $LASTEXITCODE" }
& $testExe
if ($LASTEXITCODE -ne 0) { throw "PlannerTests failed with code $LASTEXITCODE" }

$pluginDst = Join-Path $gameDir 'BepInEx\plugins\PurBridge\PurBridge.dll'
if (Test-Path (Split-Path -Parent $pluginDst)) {
  Copy-Item -Path $outDll -Destination $pluginDst -Force
  Write-Host "Deployed: $pluginDst"
}
Write-Host "Build OK: $outDll"
