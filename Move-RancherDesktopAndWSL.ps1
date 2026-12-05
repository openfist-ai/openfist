param(
    [string]$InstallDrive,
    [switch]$SkipDrivePrompt
)

$ErrorActionPreference = "Stop"

function Normalize-PathEntry {
    param([string]$Value)
    if ([string]::IsNullOrWhiteSpace($Value)) { return "" }
    return $Value.Trim().TrimEnd('\\')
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

$selectedInstallDrive = Resolve-InstallDrive -RequestedDrive $InstallDrive -DisablePrompt:$SkipDrivePrompt
$targetBase = Join-Path "$selectedInstallDrive\" "WSL"
$tempBase = Join-Path "$selectedInstallDrive\" "WSL_TEMP"
$distros = @(
    "rancher-desktop",
    "rancher-desktop-data"
)

Write-Host "[INFO] Moving Rancher Desktop WSL distros to $targetBase" -ForegroundColor Green
Write-Host "[STEP] Stopping WSL..." -ForegroundColor Cyan
wsl --shutdown
Start-Sleep -Seconds 2

New-Item -ItemType Directory -Force -Path $targetBase | Out-Null
New-Item -ItemType Directory -Force -Path $tempBase | Out-Null

try {
    # Get distro list cleanly
    $wslList = @(wsl -l -q | ForEach-Object { $_.Trim() } | Where-Object { $_ })

    foreach ($distro in $distros) {
        Write-Host "`n[STEP] Processing $distro ..." -ForegroundColor Cyan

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
}
finally {
    Write-Host "`n[STEP] Cleaning up temporary export files..." -ForegroundColor Cyan
    Remove-Item -Path $tempBase -Recurse -Force -ErrorAction SilentlyContinue
}

Write-Host "`n[STEP] Final verification:" -ForegroundColor Cyan
wsl -l -v