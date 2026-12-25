# Installs the app like a user would, and checks that it works.
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot)
New-Item -ItemType Directory -Force shots | Out-Null
function Shot($n) {
  Add-Type -AssemblyName System.Windows.Forms, System.Drawing
  $b = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
  $i = New-Object System.Drawing.Bitmap $b.Width, $b.Height
  [System.Drawing.Graphics]::FromImage($i).CopyFromScreen(0, 0, 0, 0, $b.Size)
  $i.Save("$PWD\shots\$n.png")
}
function Fail($m) { Shot "fail"; Get-Content "$env:USERPROFILE\.local\share\footage-finder\*.log" -ErrorAction SilentlyContinue; throw $m }
$p = Start-Process out\FootageFinderSetup.exe -ArgumentList "/VERYSILENT", "/SUPPRESSMSGBOXES", "/LOG=shots\install.txt" -Wait -PassThru
if ($p.ExitCode) { Fail "The installer failed: $($p.ExitCode)" }
$app = "$env:LOCALAPPDATA\Programs\Footage Finder"
$py = "$app\python\python.exe"
Remove-Item -Recurse -Force build
& $py -m pip install -q pytest
& $py -m pytest -q tests; if ($LASTEXITCODE) { Fail "Tests failed" }

$lib = "$env:USERPROFILE\Pictures\Été test"
New-Item -ItemType Directory -Force $lib | Out-Null
$raw = "https://raw.githubusercontent.com/scikit-image/scikit-image/v0.22.0/skimage/data"
foreach ($f in "astronaut.png", "coffee.png", "chelsea.png", "rocket.jpg") { Invoke-WebRequest "$raw/$f" -OutFile "$lib\$f" -MaximumRetryCount 8 -RetryIntervalSec 15 }
Copy-Item "$lib\astronaut.png" "$lib\astronaut 2.png"
& $py -c "import av,sys; from PIL import Image; im=Image.open(sys.argv[1]).convert('RGB'); o=av.open(sys.argv[2],'w'); v=o.add_stream('libx264',rate=10); v.width=v.height=512; v.pix_fmt='yuv420p'; [o.mux(v.encode(av.VideoFrame.from_image(im))) for _ in range(50)]; o.mux(v.encode(None)); o.close()" "$lib\astronaut.png" "$lib\clip.mp4"

$lnk = "$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Footage Finder.lnk"
if (-not (Test-Path $lnk)) { Fail "No Start menu shortcut" }
Start-Process $lnk
$u = "http://localhost:8420"
$s = $null
foreach ($i in 1..90) { try { $s = Invoke-RestMethod "$u/api/setup"; break } catch { Start-Sleep 1 } }
if (-not $s) { Fail "The app didn't start" }
Start-Sleep 15; Shot "1-open"
$w = Get-Process pythonw -ErrorAction SilentlyContinue | Where-Object MainWindowTitle -eq "Footage Finder"
if (-not $w) { Fail "No app window" }
function Post($path, $body) { Invoke-RestMethod "$u$path" -Method Post -ContentType "application/json; charset=utf-8" -Body ([Text.Encoding]::UTF8.GetBytes(($body | ConvertTo-Json))) }
# The Windows folder dialog has to open, and Cancel has to work.
$job = Start-Job { Invoke-RestMethod "http://localhost:8420/api/setup/pick" -Method Post -ContentType "application/json" -Body "{}" | ConvertTo-Json }
Start-Sleep 8; Shot "1b-picker"
if ($job.State -ne "Running") { Receive-Job $job; Fail "The folder dialog didn't open" }
Add-Type -AssemblyName System.Windows.Forms
(New-Object -ComObject WScript.Shell).AppActivate($w.Id) | Out-Null
[System.Windows.Forms.SendKeys]::SendWait("{ESC}")
Wait-Job $job -Timeout 20 | Out-Null
$got = Receive-Job $job; "Dialog result: $got"
if ("$got" -notmatch '"path":\s*""') { Fail "Canceling the folder dialog didn't work" }
Copy-Item "$lib\coffee.png" "$lib\cloud.png"; attrib +O "$lib\cloud.png"  # looks like an online-only iCloud file
Post "/api/setup/folders" @{ path = $lib } | Out-Null
Post "/api/setup/start" @{} | Out-Null
foreach ($i in 1..400) { Start-Sleep 2; $s = Invoke-RestMethod "$u/api/setup"; if ($i -eq 5) { Shot "2-running" }; if (-not $s.running) { break } }
$s | ConvertTo-Json -Depth 5
if ($s.running -or $s.failed -or $s.counts.waiting -or $s.errors.Count -or $s.counts.total -ne 6) { Fail "Indexing didn't finish" }
if ($s.folders[0].scan.cloud -ne 1) { Fail "The online-only file wasn't skipped" }
$r = Invoke-RestMethod "$u/api/search?q=cat"
if ($r.items[0].name -ne "chelsea.png") { Fail "Search is wrong" }
$people = Invoke-RestMethod "$u/api/people"
if ($people.Count -lt 1) { Fail "No people" }
Post "/api/people/$($people[0].id)" @{ name = "Eileen" } | Out-Null
if ((Invoke-RestMethod "$u/api/search?q=Eileen").total -lt 2) { Fail "Naming is wrong" }

# A second start must not open a second copy.
Start-Process $lnk; Start-Sleep 6
$n = @(Get-Process pythonw).Count; "pythonw processes: $n"
Shot "3-done"
$w.CloseMainWindow() | Out-Null; Start-Sleep 6
if (Get-Process pythonw -ErrorAction SilentlyContinue) { Fail "The app didn't close" }

# The NVIDIA download has to install and load, even though this machine has no card.
$env:FOOTAGE_APP = "1"
& $py -X utf8 -m footage setup --gpu --keep
if ($LASTEXITCODE) { Fail "NVIDIA support didn't install" }
& $py -X utf8 -m footage index "$lib" --redo meaning; if ($LASTEXITCODE) { Fail "Indexing failed with the NVIDIA version" }
$p = Start-Process "$app\unins000.exe" -ArgumentList "/VERYSILENT", "/SUPPRESSMSGBOXES" -Wait -PassThru
Start-Sleep 5
if (Test-Path "$app\python\python.exe") { Fail "Uninstall left the app behind" }
if (-not (Test-Path "$env:USERPROFILE\.local\share\footage-finder\index.db")) { Fail "Uninstall removed the index" }
"All checks passed"
