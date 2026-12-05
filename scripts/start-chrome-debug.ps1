# start-chrome-debug.ps1 - start the user's Chrome (or Edge) so OpenFist can work inside it (browser_attach).
#
#   powershell -ExecutionPolicy Bypass -File scripts\start-chrome-debug.ps1            # Chrome, port 9222
#   powershell -ExecutionPolicy Bypass -File scripts\start-chrome-debug.ps1 -Edge
#   powershell -ExecutionPolicy Bypass -File scripts\start-chrome-debug.ps1 -Port 9333 -Url https://mail.google.com
#
# Chrome 136+ refuses --remote-debugging-port on the DEFAULT profile, so this uses a dedicated OpenFist
# profile directory (%LOCALAPPDATA%\OpenFist\<browser>-profile). Sign in to your sites once in that window;
# the profile is persistent, so the logins stay. Extensions can be enabled there like in any profile.
# The host agent probes http://127.0.0.1:<port>/json/version (OPENFIST_CDP_URL) and, when it answers,
# browser_attach / browser_session_open(browser="chrome") work in this window instead of a Playwright browser.
param(
    [switch]$Edge,
    [switch]$Brave,
    [int]$Port = 9222,
    [string]$Url = "about:blank",
    [string]$ProfileDir = ""
)
# -Brave uses Brave (Chromium, no Google services) - the CDP target for people who left Chrome on
# privacy grounds. This never touches your DAILY browser or its profile: OpenFist gets its own
# compartmentalised profile that you sign into once, so automation and personal browsing stay separate.
$ErrorActionPreference = "Continue"

function Find-Exe([string[]]$candidates) {
    foreach ($c in $candidates) { if ($c -and (Test-Path $c)) { return $c } }
    return $null
}

if ($Brave) {
    $name = "brave"
    $exe = Find-Exe @(
        "$env:ProgramFiles\BraveSoftware\Brave-Browser\Application\brave.exe",
        "${env:ProgramFiles(x86)}\BraveSoftware\Brave-Browser\Application\brave.exe",
        "$env:LOCALAPPDATA\BraveSoftware\Brave-Browser\Application\brave.exe"
    )
} elseif ($Edge) {
    $name = "edge"
    $exe = Find-Exe @(
        "$env:ProgramFiles(x86)\Microsoft\Edge\Application\msedge.exe",
        "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe"
    )
} else {
    $name = "chrome"
    $exe = Find-Exe @(
        "$env:ProgramFiles\Google\Chrome\Application\chrome.exe",
        "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe",
        "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe"
    )
}
if (-not $exe) { Write-Host "Could not find the $name executable. Try -Brave or -Edge, or install that browser." -ForegroundColor Red; exit 2 }

if (-not $ProfileDir) { $ProfileDir = Join-Path $env:LOCALAPPDATA "OpenFist\$name-profile" }
New-Item -ItemType Directory -Force -Path $ProfileDir | Out-Null

# already listening?
try {
    $v = Invoke-RestMethod -UseBasicParsing -TimeoutSec 2 "http://127.0.0.1:$Port/json/version"
    Write-Host "A debuggable browser is already listening on port $Port ($($v.Browser)). Nothing to do."
    exit 0
} catch {}

$args = @(
    "--remote-debugging-port=$Port",
    "--remote-allow-origins=*",
    "--user-data-dir=$ProfileDir",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-blink-features=AutomationControlled",
    $Url
)
Write-Host "starting $name with profile $ProfileDir on CDP port $Port ..."
Start-Process -FilePath $exe -ArgumentList $args | Out-Null

$ok = $false
for ($i = 0; $i -lt 20; $i++) {
    Start-Sleep -Milliseconds 500
    try { $v = Invoke-RestMethod -UseBasicParsing -TimeoutSec 2 "http://127.0.0.1:$Port/json/version"; $ok = $true; break } catch {}
}
if ($ok) {
    Write-Host "ready: $($v.Browser)  ->  OPENFIST_CDP_URL=http://127.0.0.1:$Port"
    Write-Host "Sign in to the sites you want OpenFist to use in this window. Ask the agent things like:"
    Write-Host "  'in my chrome, open gmail and tell me my newest unread subject'"
} else {
    Write-Host "the browser started but port $Port never answered; check that nothing else uses it." -ForegroundColor Red
    exit 1
}
