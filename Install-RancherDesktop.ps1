# ================================================
# Rancher Desktop + WSL 2 Full Automated Install
# Container-only (no Kubernetes) - Docker-compatible
# Run as Administrator (script self-elevates)
# ================================================

param(
    [switch]$ElevatedRun,
    [string]$PathSyncFile,
    [string]$InstallDrive,
    [switch]$SkipDrivePrompt
)

$isDotSourced = $MyInvocation.InvocationName -eq '.'

function Normalize-PathEntry {
    param([string]$Value)
    if ([string]::IsNullOrWhiteSpace($Value)) { return "" }
    return $Value.Trim().TrimEnd('\\')
}

function Add-ProcessPathEntryIfMissing {
    param([Parameter(Mandatory = $true)][string]$Entry)

    $normalizedEntry = Normalize-PathEntry -Value $Entry
    if (-not $normalizedEntry) { return $false }

    $existingEntries = @()
    if (-not [string]::IsNullOrWhiteSpace($env:Path)) {
        $existingEntries = $env:Path -split ';' | Where-Object { $_ }
    }

    foreach ($item in $existingEntries) {
        if ((Normalize-PathEntry -Value $item).Equals($normalizedEntry, [System.StringComparison]::OrdinalIgnoreCase)) {
            return $false
        }
    }

    $env:Path = "$Entry;$env:Path"
    return $true
}

# Self-elevate
if (-not ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host "[INFO] Restarting as Administrator..." -ForegroundColor Yellow

    $syncFile = Join-Path $env:TEMP ("rd-path-sync-{0}.json" -f [Guid]::NewGuid().ToString("N"))
    $argList = "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`" -ElevatedRun -PathSyncFile `"$syncFile`""

    if (-not [string]::IsNullOrWhiteSpace($InstallDrive)) {
        $argList += " -InstallDrive `"$InstallDrive`""
    }

    if ($SkipDrivePrompt) {
        $argList += " -SkipDrivePrompt"
    }

    Start-Process PowerShell -ArgumentList $argList -Verb RunAs -Wait

    # Best effort: update PATH in the current shell session after elevated install finishes.
    if (Test-Path $syncFile) {
        try {
            $syncData = Get-Content -Path $syncFile -Raw | ConvertFrom-Json
            if ($syncData -and $syncData.ToolPaths) {
                $toolPaths = @($syncData.ToolPaths)
                $sessionPathChanged = $false
                foreach ($toolPath in $toolPaths) {
                    if (-not $toolPath) { continue }
                    if (Add-ProcessPathEntryIfMissing -Entry $toolPath) {
                        $sessionPathChanged = $true
                    }
                }
                if ($sessionPathChanged) {
                    Write-Host "[OK] Updated PATH in this PowerShell session." -ForegroundColor Green
                } else {
                    Write-Host "[OK] Current PowerShell session PATH was already up to date." -ForegroundColor Green
                }
            }
        }
        catch {
            Write-Host "[WARN] Could not read PATH sync data from elevated process." -ForegroundColor Yellow
        }
        finally {
            Remove-Item -Path $syncFile -Force -ErrorAction SilentlyContinue
        }
    } else {
        Write-Host "[WARN] Elevated setup did not return PATH sync data (UAC may have been cancelled)." -ForegroundColor Yellow
    }

    Write-Host "[NOTE] If you launch with 'powershell -File ...', PATH updates only affect that child process."
    Write-Host "[NOTE] For same-window PATH persistence, run: .\Install-RancherDesktop.ps1"

    if (-not $isDotSourced) {
        Write-Host "[ACTION] To refresh PATH in your current terminal now, run:" -ForegroundColor Yellow
        Write-Host '  $env:Path = [Environment]::GetEnvironmentVariable("Path","Machine") + ";" + [Environment]::GetEnvironmentVariable("Path","User")'
    }

    return
}

$ErrorActionPreference = "Stop"
Write-Host "[INFO] Starting Rancher Desktop + WSL 2 setup..." -ForegroundColor Green

$rebootRecommended = $false

function Test-WindowsFeatureEnabled {
    param(
        [Parameter(Mandatory = $true)]
        [string]$FeatureName
    )

    try {
        $feature = Get-WindowsOptionalFeature -Online -FeatureName $FeatureName -ErrorAction Stop
        return $feature.State -eq "Enabled"
    } catch {
        return $false
    }
}

function Test-PendingReboot {
    $rebootRegistryPaths = @(
        "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending",
        "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired"
    )

    foreach ($path in $rebootRegistryPaths) {
        if (Test-Path $path) {
            return $true
        }
    }

    try {
        $sessionManager = Get-ItemProperty -Path "HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager" -Name PendingFileRenameOperations -ErrorAction SilentlyContinue
        if ($sessionManager.PendingFileRenameOperations) {
            return $true
        }
    }
    catch {
        # Best effort only
    }

    return $false
}

function Test-PathContainsEntry {
    param(
        [string]$PathValue,
        [string]$Entry
    )

    if ([string]::IsNullOrWhiteSpace($Entry)) {
        return $false
    }

    $normalizedEntry = $Entry.Trim().TrimEnd('\\')
    $entries = @()

    if (-not [string]::IsNullOrWhiteSpace($PathValue)) {
        $entries = $PathValue -split ';' | Where-Object { $_ }
    }

    foreach ($p in $entries) {
        if ($p.Trim().TrimEnd('\\').Equals($normalizedEntry, [System.StringComparison]::OrdinalIgnoreCase)) {
            return $true
        }
    }

    return $false
}

function Add-MachinePathEntry {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Entry
    )

    $machinePath = [Environment]::GetEnvironmentVariable("Path", "Machine")
    if (Test-PathContainsEntry -PathValue $machinePath -Entry $Entry) {
        return $false
    }

    if ([string]::IsNullOrWhiteSpace($machinePath)) {
        $newMachinePath = $Entry
    } else {
        $newMachinePath = "$machinePath;$Entry"
    }

    [Environment]::SetEnvironmentVariable("Path", $newMachinePath, "Machine")
    return $true
}

function Broadcast-EnvironmentChange {
    try {
        if (-not ("Win32.NativeMethods" -as [type])) {
            Add-Type @"
using System;
using System.Runtime.InteropServices;
namespace Win32 {
    public static class NativeMethods {
        [DllImport("user32.dll", SetLastError = true, CharSet = CharSet.Auto)]
        public static extern IntPtr SendMessageTimeout(
            IntPtr hWnd,
            uint Msg,
            UIntPtr wParam,
            string lParam,
            uint fuFlags,
            uint uTimeout,
            out UIntPtr lpdwResult
        );
    }
}
"@ | Out-Null
        }

        $HWND_BROADCAST = [IntPtr]0xffff
        $WM_SETTINGCHANGE = 0x001A
        $SMTO_ABORTIFHUNG = 0x0002
        $result = [UIntPtr]::Zero

        [void][Win32.NativeMethods]::SendMessageTimeout(
            $HWND_BROADCAST,
            $WM_SETTINGCHANGE,
            [UIntPtr]::Zero,
            "Environment",
            $SMTO_ABORTIFHUNG,
            5000,
            [ref]$result
        )
    }
    catch {
        Write-Host "[WARN] Could not broadcast PATH update to existing desktop apps. New terminals will still use updated PATH." -ForegroundColor Yellow
    }
}

function Test-CmdPathTool {
    param(
        [Parameter(Mandatory = $true)]
        [string]$ToolName
    )

    $output = cmd.exe /d /c "where $ToolName 2>nul"
    if ($LASTEXITCODE -eq 0) {
        Write-Host "[OK] cmd.exe resolves $ToolName" -ForegroundColor Green
        $output | Out-Host
    } else {
        Write-Host "[WARN] cmd.exe cannot resolve $ToolName yet. Open a new terminal or reboot/sign out if needed." -ForegroundColor Yellow
    }
}

function Resolve-InstallDrive {
    param(
        [string]$RequestedDrive,
        [switch]$DisablePrompt
    )

    if ([string]::IsNullOrWhiteSpace($RequestedDrive) -and -not $DisablePrompt) {
        Write-Host "[STEP] Select the drive for Rancher Desktop WSL storage (default: C:)" -ForegroundColor Cyan
        $drives = Get-PSDrive -PSProvider FileSystem | Where-Object { $_.Name -match '^[A-Za-z]$' } | Sort-Object Name
        foreach ($drive in $drives) {
            $freeGb = [Math]::Round(($drive.Free / 1GB), 2)
            Write-Host ("   - {0}: ({1} GB free)" -f $drive.Name.ToUpperInvariant(), $freeGb)
        }

        $userChoice = Read-Host "Enter drive letter (for example D)"
        if (-not [string]::IsNullOrWhiteSpace($userChoice)) {
            $RequestedDrive = $userChoice
        }
    }

    if ([string]::IsNullOrWhiteSpace($RequestedDrive)) {
        $RequestedDrive = "C"
    }

    $driveLetter = $RequestedDrive.Trim().TrimEnd(':').TrimEnd('\\').ToUpperInvariant()
    if ($driveLetter.Length -ne 1 -or $driveLetter -notmatch '^[A-Z]$') {
        throw "Invalid drive selection '$RequestedDrive'. Please provide a valid drive letter (for example C or D)."
    }

    $driveRoot = "$driveLetter`:\"
    if (-not (Test-Path $driveRoot)) {
        throw "Drive $driveLetter`: does not exist or is not currently available."
    }

    return "$driveLetter`:"
}

function Get-WslDistributionBasePath {
    param(
        [Parameter(Mandatory = $true)]
        [string]$DistributionName
    )

    $lxssRoot = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Lxss"
    if (-not (Test-Path $lxssRoot)) {
        return $null
    }

    $subKeys = Get-ChildItem -Path $lxssRoot -ErrorAction SilentlyContinue
    foreach ($subKey in $subKeys) {
        try {
            $props = Get-ItemProperty -Path $subKey.PSPath -ErrorAction Stop
            if ($props.DistributionName -eq $DistributionName) {
                return $props.BasePath
            }
        }
        catch {
            # Best effort only
        }
    }

    return $null
}

function Move-RancherDesktopWslDistros {
    param(
        [Parameter(Mandatory = $true)]
        [string]$TargetDrive
    )

    $targetBase = Join-Path "$TargetDrive\" "WSL"
    $tempBase = Join-Path "$TargetDrive\" "WSL_TEMP"
    $distros = @(
        "rancher-desktop",
        "rancher-desktop-data"
    )

    Write-Host "[STEP] Preparing to move Rancher Desktop WSL distros to $targetBase" -ForegroundColor Cyan
    wsl --shutdown
    Start-Sleep -Seconds 2

    New-Item -ItemType Directory -Force -Path $targetBase | Out-Null
    New-Item -ItemType Directory -Force -Path $tempBase | Out-Null

    $wslList = @(wsl -l -q | ForEach-Object { $_.Trim() } | Where-Object { $_ })

    foreach ($distro in $distros) {
        Write-Host "[STEP] Processing $distro ..." -ForegroundColor Cyan

        if ($wslList -notcontains $distro) {
            Write-Host "[WARN] Skipping $distro (not found)." -ForegroundColor Yellow
            continue
        }

        $installPath = Join-Path $targetBase $distro
        $currentBasePath = Get-WslDistributionBasePath -DistributionName $distro

        if ($currentBasePath -and (Normalize-PathEntry -Value $currentBasePath).Equals((Normalize-PathEntry -Value $installPath), [System.StringComparison]::OrdinalIgnoreCase)) {
            Write-Host "[OK] $distro already located at $installPath. Skipping move." -ForegroundColor Green
            continue
        }

        $tarPath = Join-Path $tempBase "$distro.tar"

        if (Test-Path $tarPath) {
            Remove-Item -Path $tarPath -Force -ErrorAction SilentlyContinue
        }

        if (Test-Path $installPath) {
            throw "Target path already exists: $installPath. Move or delete it first, then rerun."
        }

        Write-Host "[STEP] Exporting $distro ..."
        wsl --export $distro $tarPath
        if (-not (Test-Path $tarPath)) {
            throw "Export failed for $distro."
        }

        Write-Host "[STEP] Unregistering $distro ..."
        wsl --unregister $distro

        Write-Host "[STEP] Importing $distro to $installPath ..."
        New-Item -ItemType Directory -Force -Path $installPath | Out-Null
        wsl --import $distro $installPath $tarPath --version 2

        Write-Host "[OK] $distro moved successfully." -ForegroundColor Green
    }

    Write-Host "[STEP] Cleaning temporary WSL export files..."
    Remove-Item -Path $tempBase -Recurse -Force -ErrorAction SilentlyContinue
}

function Start-RancherDesktopContainerMode {
    param(
        [Parameter(Mandatory = $true)]
        [string]$RdctlPath
    )

    & $RdctlPath start `
        --kubernetes.enabled=false `
        --container-engine.name=moby `
        --application.start-in-background `
        --no-modal-dialogs `
        --virtual-machine.memory-in-gb 4 `
        --virtual-machine.number-cpus 2 `
        --application.telemetry.enabled=false `
        --application.updater.enabled=true
}

# 1. Bare-minimum WSL 2
Write-Host "[STEP] Checking WSL 2 + Virtual Machine Platform features..."
$pendingRebootDetected = Test-PendingReboot
if ($pendingRebootDetected) {
    Write-Host "[WARN] Windows already has a pending reboot. WSL/Rancher Desktop setup may fail until reboot is completed." -ForegroundColor Yellow
    $rebootRecommended = $true
}

$wslFeatureEnabled = Test-WindowsFeatureEnabled -FeatureName "Microsoft-Windows-Subsystem-Linux"
$vmFeatureEnabled  = Test-WindowsFeatureEnabled -FeatureName "VirtualMachinePlatform"

if ($wslFeatureEnabled -and $vmFeatureEnabled) {
    Write-Host "[OK] Windows features already enabled. Skipping feature install." -ForegroundColor Green
} else {
    Write-Host "[STEP] Enabling missing Windows features..."

    if (-not $wslFeatureEnabled) {
        dism.exe /online /enable-feature /featurename:Microsoft-Windows-Subsystem-Linux /all /norestart | Out-Null
    }

    if (-not $vmFeatureEnabled) {
        dism.exe /online /enable-feature /featurename:VirtualMachinePlatform /all /norestart | Out-Null
    }

    $rebootRecommended = $true
}

$wslStatusRaw = & wsl --status 2>&1
$wslStatusExitCode = $LASTEXITCODE
$wslStatus = $wslStatusRaw | Out-String
$wslDefaultIs2 = ($wslStatusExitCode -eq 0) -and ($wslStatus -match "Default Version:\s*2")

if ($wslDefaultIs2) {
    Write-Host "[OK] WSL already configured for default version 2. Skipping WSL install." -ForegroundColor Green
    Write-Host "[STEP] Updating WSL kernel..."
    wsl --update
} else {
    Write-Host "[STEP] Installing WSL kernel + setting default to WSL 2..."
    wsl --install --no-distribution  # bare kernel only (no extra Ubuntu prompt)
    wsl --set-default-version 2
    wsl --update
}

# Optional: clean shutdown
wsl --shutdown

if ($rebootRecommended) {
    Write-Host "[WARN] WSL prerequisites changed or Windows has pending reboot state." -ForegroundColor Yellow
    Write-Host "[ACTION] Restart Windows now, then re-run this script to finish Rancher Desktop setup." -ForegroundColor Yellow
    return
} else {
    Write-Host "[OK] WSL 2 ready (no feature reinstall needed)" -ForegroundColor Green
}

$selectedInstallDrive = Resolve-InstallDrive -RequestedDrive $InstallDrive -DisablePrompt:$SkipDrivePrompt
$moveRancherDistroToSelectedDrive = $selectedInstallDrive.ToUpperInvariant() -ne "C:"
Write-Host "[OK] Selected install drive: $selectedInstallDrive" -ForegroundColor Green

# 2/3. Detect Rancher Desktop install and avoid reinstall if already present
$rdctlCandidates = @(
    (Join-Path $env:ProgramFiles "Rancher Desktop\resources\resources\win32\bin\rdctl.exe"),
    "$env:LOCALAPPDATA\Programs\Rancher Desktop\resources\resources\win32\bin\rdctl.exe"
)

$rdctl = $rdctlCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1

if ($rdctl) {
    Write-Host "[OK] Rancher Desktop already installed. Skipping reinstall." -ForegroundColor Green
} else {
    Write-Host "[STEP] Fetching latest Rancher Desktop..."
    $latest = Invoke-RestMethod -Uri "https://api.github.com/repos/rancher-sandbox/rancher-desktop/releases/latest"
    $msiAsset = $latest.assets | Where-Object { $_.name -like "Rancher.Desktop.Setup.*.msi" } | Select-Object -First 1
    $msiUrl = $msiAsset.browser_download_url
    $msiPath = "$env:TEMP\RancherDesktop-Latest.msi"

    Invoke-WebRequest -Uri $msiUrl -OutFile $msiPath -UseBasicParsing
    Write-Host "[OK] Downloaded: $($msiAsset.name)" -ForegroundColor Cyan

    Write-Host "[STEP] Silently installing Rancher Desktop..."
    Start-Process msiexec.exe -ArgumentList "/i `"$msiPath`" /quiet /norestart" -Wait

    # Wait a few seconds for files to appear
    Start-Sleep -Seconds 5

    $rdctl = $rdctlCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
    if (-not $rdctl) {
        throw "Rancher Desktop install completed but rdctl.exe was not found in expected locations."
    }
}

$rdBin = Split-Path -Parent $rdctl

# 3.5 Ensure Docker CLI is available on Windows PATH
Write-Host "[STEP] Ensuring Rancher Desktop tools are available on Windows PATH (PowerShell + cmd.exe)..."

$dockerExeCandidates = @(
    (Join-Path $rdBin "docker.exe"),
    (Join-Path "$env:LOCALAPPDATA\rancher-desktop\bin" "docker.exe")
)

$dockerExe = $dockerExeCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1

if (-not $dockerExe) {
    throw "Could not locate docker.exe from Rancher Desktop in expected locations."
}

$toolPathCandidates = @(
    $rdBin,
    (Split-Path -Parent $dockerExe),
    "$env:LOCALAPPDATA\rancher-desktop\bin"
) | Where-Object { $_ -and (Test-Path $_) } | Select-Object -Unique

$machinePathChanged = $false
$processPathChanged = $false

foreach ($toolPath in $toolPathCandidates) {
    # Add for current script session immediately
    if (Add-ProcessPathEntryIfMissing -Entry $toolPath) {
        $processPathChanged = $true
        Write-Host "[OK] Added to current session PATH: $toolPath" -ForegroundColor Green
    } else {
        Write-Host "[OK] Already in current session PATH: $toolPath" -ForegroundColor Green
    }

    # Persist for all users (requires admin, script already self-elevates)
    if (Add-MachinePathEntry -Entry $toolPath) {
        $machinePathChanged = $true
        Write-Host "[OK] Added to machine PATH: $toolPath" -ForegroundColor Green
    } else {
        Write-Host "[OK] Already in machine PATH: $toolPath" -ForegroundColor Green
    }
}

if ($machinePathChanged) {
    Broadcast-EnvironmentChange
} else {
    Write-Host "[OK] Machine PATH already up to date. No environment broadcast needed." -ForegroundColor Green
}

if (-not $processPathChanged) {
    Write-Host "[OK] Current session PATH already up to date." -ForegroundColor Green
}

if ($PathSyncFile) {
    try {
        [PSCustomObject]@{
            ToolPaths = $toolPathCandidates
        } | ConvertTo-Json -Depth 5 | Set-Content -Path $PathSyncFile -Encoding UTF8
    } catch {
        Write-Host "[WARN] Could not write PATH sync file for caller session update." -ForegroundColor Yellow
    }
}

# 4. Configure container-only mode via rdctl start (best way for automation)
Write-Host "[STEP] Configuring: Docker (moby) + Kubernetes disabled + background + minimal resources..."
Start-RancherDesktopContainerMode -RdctlPath $rdctl

if ($moveRancherDistroToSelectedDrive) {
    Write-Host "[STEP] Moving Rancher Desktop WSL distributions to $selectedInstallDrive..." -ForegroundColor Cyan
    try {
        & $rdctl shutdown --no-modal-dialogs | Out-Null
    }
    catch {
        Write-Host "[WARN] Unable to gracefully stop Rancher Desktop before WSL move. Continuing..." -ForegroundColor Yellow
    }

    Move-RancherDesktopWslDistros -TargetDrive $selectedInstallDrive

    Write-Host "[STEP] Restarting Rancher Desktop after WSL move..." -ForegroundColor Cyan
    Start-RancherDesktopContainerMode -RdctlPath $rdctl
} else {
    Write-Host "[OK] Install drive C: selected. Keeping default WSL storage location." -ForegroundColor Green
}

# 5. Verification
Write-Host "`n[STEP] Verifying configuration..." -ForegroundColor Cyan
& $rdctl list-settings | Select-String -Pattern "kubernetes|containerEngine|virtualMachine" | Out-Host
docker --version | Out-Host

try {
    docker compose version | Out-Host
} catch {
    Write-Host "[WARN] docker compose plugin not available yet (Rancher may still be initializing)." -ForegroundColor Yellow
}

Write-Host "[STEP] Verifying cmd.exe PATH resolution for installed tools..." -ForegroundColor Cyan
Test-CmdPathTool -ToolName "docker"
Test-CmdPathTool -ToolName "nerdctl"
Test-CmdPathTool -ToolName "rdctl"

Write-Host "`n[OK] Setup complete!" -ForegroundColor Green
Write-Host "   - Rancher Desktop is running with ONLY the container engine (moby/Docker compatible)"
Write-Host "   - Kubernetes is disabled"
Write-Host "   - docker / docker-compose / nerdctl commands now work from PowerShell or any WSL distro"

# Optional final touches
wsl --shutdown
Write-Host "`n[TIP] Quick test:" -ForegroundColor Yellow
Write-Host "   docker --version"
Write-Host "   docker run --rm hello-world"
Write-Host "   docker compose version"

Write-Host "`n[NOTE] For Oracle Linux WSL integration:"
Write-Host "   1. Import your Oracle Linux distro: wsl --import OracleLinux ..."
Write-Host "   2. Open Rancher Desktop -> Preferences -> WSL -> enable integration for that distro"
Write-Host "   3. In Oracle Linux shell: docker --version will now work"