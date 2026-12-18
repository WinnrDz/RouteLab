$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Vendor = Join-Path $Root 'vendor'
$Build = Join-Path $Root 'build'
$Dist = Join-Path $Root 'dist'
$MsiName = 'OpenVPN-2.7.10-I001-amd64.msi'
$MsiUrl = "https://swupdate.openvpn.org/community/releases/$MsiName"
$SourceName = 'openvpn-2.7.10.tar.gz'
$SourceUrl = "https://swupdate.openvpn.org/community/releases/$SourceName"
$MsiPath = Join-Path $Vendor $MsiName
$SourcePath = Join-Path $Vendor $SourceName

# Inno Setup is a build-time compiler only. Bootstrap a portable copy locally
# so developers do not need to install it system-wide or configure PATH.
$InnoVersion = '6.7.4'
$InnoInstallerName = "innosetup-$InnoVersion.exe"
$InnoInstallerUrl = "https://github.com/jrsoftware/issrc/releases/download/is-6_7_4/$InnoInstallerName"
$InnoInstallerPath = Join-Path $Vendor $InnoInstallerName
$InnoPortableDir = Join-Path $Vendor "InnoSetup-$InnoVersion"

New-Item -ItemType Directory -Force -Path $Vendor, $Build, $Dist | Out-Null

# Prefer the Python launcher because it selects an installed Python version
# reliably on Windows. Fall back to python.exe if the launcher is unavailable.
$PythonCommand = $null
$PythonArgs = @()
$PyLauncher = Get-Command py -ErrorAction SilentlyContinue
if ($PyLauncher) {
    $PythonCommand = $PyLauncher.Source
    $PythonArgs = @('-3')
} else {
    $PythonExe = Get-Command python -ErrorAction SilentlyContinue
    if ($PythonExe) {
        $PythonCommand = $PythonExe.Source
    }
}
if (-not $PythonCommand) {
    throw 'Python 3.10+ is required on the developer build machine. Install Python or enable the Windows py launcher.'
}

# Keep the -c expression free of nested quotes. This avoids PowerShell's
# native-command argument quoting from stripping Python string delimiters.
$PythonVersionCode = & $PythonCommand @PythonArgs -c 'import sys; print(sys.version_info.major * 100 + sys.version_info.minor)'
if ($LASTEXITCODE -ne 0 -or -not $PythonVersionCode) {
    throw "Could not query Python version using $PythonCommand."
}
try {
    $PythonVersionNumber = [int]($PythonVersionCode | Select-Object -First 1)
} catch {
    throw "Python returned an invalid version code: $PythonVersionCode"
}
if ($PythonVersionNumber -lt 310) {
    $FoundMajor = [math]::Floor($PythonVersionNumber / 100)
    $FoundMinor = $PythonVersionNumber % 100
    throw "Python 3.10+ required; found $FoundMajor.$FoundMinor"
}
$FoundMajor = [math]::Floor($PythonVersionNumber / 100)
$FoundMinor = $PythonVersionNumber % 100
Write-Host "Using Python $FoundMajor.$FoundMinor ($PythonCommand)" -ForegroundColor Cyan

# First reuse a normal installation if one already exists.
$Iscc = $null
$IsccCandidates = @(
    (Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe'),
    (Join-Path $env:ProgramFiles 'Inno Setup 6\ISCC.exe'),
    (Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 7\ISCC.exe'),
    (Join-Path $env:ProgramFiles 'Inno Setup 7\ISCC.exe'),
    'ISCC.exe'
)
foreach ($Candidate in $IsccCandidates) {
    if ($Candidate -and (Test-Path -LiteralPath $Candidate -PathType Leaf)) {
        $Iscc = (Resolve-Path -LiteralPath $Candidate).Path
        break
    }
    if ($Candidate -eq 'ISCC.exe') {
        $Command = Get-Command ISCC.exe -ErrorAction SilentlyContinue
        if ($Command) { $Iscc = $Command.Source; break }
    }
}

# If no compiler is installed, download the official signed Inno Setup 6.7.4
# installer and run it in its documented portable mode under vendor/.
if (-not $Iscc) {
    $PortableCompiler = Join-Path $InnoPortableDir 'ISCC.exe'
    if (Test-Path -LiteralPath $PortableCompiler -PathType Leaf) {
        $Iscc = $PortableCompiler
    } else {
        if (-not (Test-Path -LiteralPath $InnoInstallerPath)) {
            Write-Host "Downloading official Inno Setup $InnoVersion build compiler..." -ForegroundColor Cyan
            Invoke-WebRequest -Uri $InnoInstallerUrl -OutFile $InnoInstallerPath
        }

        $InnoSignature = Get-AuthenticodeSignature -FilePath $InnoInstallerPath
        if ($InnoSignature.Status -ne 'Valid') {
            throw "Inno Setup signature validation failed: $($InnoSignature.Status). Refusing to run the compiler installer."
        }
        if ($InnoSignature.SignerCertificate.Subject -notmatch 'Pyrsys B\.V\.') {
            throw "Unexpected Inno Setup signer: $($InnoSignature.SignerCertificate.Subject). Refusing to run the compiler installer."
        }

        Write-Host 'Extracting portable Inno Setup compiler locally (no system-wide install)...' -ForegroundColor Cyan
        New-Item -ItemType Directory -Force -Path $InnoPortableDir | Out-Null
        $InnoArguments = '/PORTABLE=1 /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP- /CURRENTUSER /DIR="' + $InnoPortableDir + '"'
        $InnoProcess = Start-Process -FilePath $InnoInstallerPath -ArgumentList $InnoArguments -Wait -PassThru
        if ($InnoProcess.ExitCode -ne 0) {
            throw "Portable Inno Setup bootstrap failed with exit code $($InnoProcess.ExitCode)."
        }

        $CompilerFile = Get-ChildItem -LiteralPath $InnoPortableDir -Filter 'ISCC.exe' -File -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1
        if (-not $CompilerFile) {
            throw "Inno Setup bootstrap completed, but ISCC.exe was not found under $InnoPortableDir."
        }
        $Iscc = $CompilerFile.FullName
    }
}
Write-Host "Using Inno Setup compiler: $Iscc" -ForegroundColor Cyan

if (-not (Test-Path -LiteralPath $MsiPath)) {
    Write-Host "Downloading official OpenVPN runtime: $MsiName"
    Invoke-WebRequest -Uri $MsiUrl -OutFile $MsiPath
}
if (-not (Test-Path -LiteralPath $SourcePath)) {
    Write-Host "Downloading matching OpenVPN source: $SourceName"
    Invoke-WebRequest -Uri $SourceUrl -OutFile $SourcePath
}

$Signature = Get-AuthenticodeSignature -FilePath $MsiPath
if ($Signature.Status -ne 'Valid') {
    throw "OpenVPN MSI signature validation failed: $($Signature.Status). Refusing to bundle it."
}
if ($Signature.SignerCertificate.Subject -notmatch 'OpenVPN') {
    throw "Unexpected MSI signer: $($Signature.SignerCertificate.Subject). Refusing to bundle it."
}

Write-Host 'Installing/updating build-only Python packages...'
& $PythonCommand @PythonArgs -m pip install --upgrade pyinstaller
if ($LASTEXITCODE -ne 0) { throw 'Could not install PyInstaller.' }

Write-Host 'Building RouteLab executable...'
& $PythonCommand @PythonArgs -m PyInstaller --noconfirm --clean --onefile --windowed `
    --name RouteLab `
    --distpath $Dist `
    --workpath (Join-Path $Build 'pyinstaller') `
    (Join-Path $Root 'routelab.py')
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller build failed.' }

Write-Host 'Compiling the single self-contained RouteLab installer...'
& $Iscc "/DAppVersion=0.4.0" "/DOpenVpnMsi=$MsiPath" "/DOpenVpnSource=$SourcePath" `
    (Join-Path $Root 'installer\RouteLab.iss')
if ($LASTEXITCODE -ne 0) { throw 'Inno Setup compilation failed.' }

$Installer = Join-Path $Dist 'RouteLab-Setup-x64.exe'
if (-not (Test-Path -LiteralPath $Installer)) { throw 'Installer output was not created.' }
Write-Host "`nSUCCESS: $Installer" -ForegroundColor Green
