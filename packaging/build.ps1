# Builds out\FootageFinderSetup.exe. Runs on Windows with NuGet and Inno Setup.
$ErrorActionPreference = "Stop"
$PSNativeCommandUseErrorActionPreference = $true
Set-Location (Split-Path $PSScriptRoot)
nuget install python -Version 3.13.5 -ExcludeVersion -OutputDirectory build\nuget
Move-Item build\nuget\python\tools build\python
$py = "build\python\python.exe"
& $py -m pip install --no-cache-dir torch==2.14.1 torchvision==0.29.1 --index-url https://download.pytorch.org/whl/cpu
& $py -m pip install --no-cache-dir ".[app]"
# PyTorch and others need the Visual C++ runtime, which a new computer might not have.
foreach ($d in "msvcp140", "msvcp140_1", "msvcp140_2", "vcruntime140", "vcruntime140_1", "concrt140", "vcomp140") {
  if (Test-Path "$env:SystemRoot\System32\$d.dll") { Copy-Item "$env:SystemRoot\System32\$d.dll" build\python -Force }
}
Remove-Item -Recurse -Force build\python\Lib\site-packages\torch\include, build\python\Lib\test, build\python\include -ErrorAction SilentlyContinue
Get-ChildItem build\python\Lib\site-packages\torch\lib -Filter *.lib | Remove-Item
$env:APP_VERSION = (& $py -c "import importlib.metadata as m; print(m.version('footage-finder'))")
$iscc = @("${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 7\ISCC.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) { throw "Inno Setup wasn't found" }
& $iscc /Qp packaging\installer.iss
Get-Item out\*.exe | Format-Table Name, Length
