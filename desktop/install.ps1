# Installs the Daedalus desktop application on Windows into a folder of its own, from PowerShell -
# the same steps as install.sh, which covers macOS and Linux:
#
#   irm https://raw.githubusercontent.com/anchor-inference/daedalus/main/desktop/install.ps1 | iex
#
# Daedalus-Setup-x64.exe from the releases page is the ordinary way to install it; this is for an
# installation in a folder of the operator's choosing, and for upgrading one an older archive made.
# The application keeps its data in %LOCALAPPDATA%\Daedalus\data either way; an older installation
# that kept data\ inside its folder is moved there by its first start.
#
# It takes the newest desktop-v* release GitHub does not flag as a pre-release - a release
# candidate's tag (desktop-v1.0.0-rc.1) included - downloads daedalus-desktop-windows-amd64.zip, checks it
# against the release's SHA256SUMS, refuses an archive with a path that would land outside the
# folder, and unpacks it into .\Daedalus (or $env:DAEDALUS_DIR).
#
# Run again over an installation that already has data, it never replaces anything itself: a
# launcher that has `daedalus-desktop.exe upgrade` and can read the chosen tag is handed over to, and
# one too old for that command (v0.12.0 and before) or for a release candidate's tag (v0.25.0 and
# before) is upgraded by the launcher just downloaded and checked, as a bridge
# (`upgrade --bridge`) — the same yes, the same protection of the data (a checked backup, on
# Windows) with the old launcher's files kept aside before anything is replaced, and the same
# rollback.
#
# The release's signature over its tag and SHA256SUMS, by the project's release key, proves who
# published it, and the checksum catches a broken download. The executable itself carries no
# Authenticode signature, so SmartScreen warns on the first start.
#
# DAEDALUS_RELEASES_API and DAEDALUS_DOWNLOAD_BASE point it at another release source (a local
# fixture); it says so when they are set.
#
# This script has not yet been run on a real Windows machine (desktop/UPDATES.md).

# Under `irm ... | iex` this runs inside the user's own PowerShell session, so nothing here calls
# `exit`, which would close that window together with the message explaining why. Every failure is
# thrown, caught once at the bottom, printed, and left in $LASTEXITCODE; only a run as a script file
# (`powershell -File install.ps1`) ends with `exit`, where that is what the caller wants.

$ErrorActionPreference = 'Stop'

# The release keys this installer trusts (signify public keys, the base64 line), the same as the
# launcher's (desktop/signing.go, desktop/SIGNING.md): the project's release key, id df535393fa2485a1
# (minisign shows it as A18524FA935353DF). A release is installed only if SHA256SUMS.sig verifies —
# over "daedalus-release <tag>" and SHA256SUMS together — before anything from it is unpacked or run.
# Windows PowerShell has no Ed25519 of its own; the check uses OpenSSL 3 (on PATH, or the one Git for
# Windows ships) and without it the installer refuses. This script, arriving by `irm | iex` over TLS
# unsigned, cannot vouch for itself: compare the key fingerprint it prints with one published outside
# GitHub (SIGNING.md). None of this has been run on Windows yet.
$ReleaseKeys = @('RWTfU1OT+iSFoaxGzNfGzkwHdVs2o8WmnCzBUo/LBUw2L4ssGN4xYx/2')

function Fail([string]$message) {
    throw [System.InvalidOperationException]::new($message)
}

# Prop reads a property that may be missing, which Set-StrictMode would otherwise turn into an error.
function Prop($object, [string]$name) {
    $property = $object.PSObject.Properties[$name]
    if ($property) { return $property.Value }
    return $null
}

# Get-ReleaseVersion reads a tag exactly as the launcher does (release.go, parseVersion), or answers
# $null: desktop-vX.Y.Z with no leading zeros, optionally followed by a pre-release - dot-separated
# identifiers of letters, digits and hyphens, a number among them without a leading zero - and no
# build metadata. [version] cannot read a suffix at all, which is why the tags are not sorted with it
# any more. [0-9] rather than \d, which .NET lets match any Unicode digit, and -cmatch, so that the
# prefix is the launcher's in its case too.
function Get-ReleaseVersion([string]$tag) {
    # -cmatch, not -cnotmatch: $Matches is filled only by a match that answers true.
    if (-not ($tag -cmatch '^desktop-v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$')) { return $null }
    try {
        $core = [long[]]@([long]::Parse($Matches[1]), [long]::Parse($Matches[2]), [long]::Parse($Matches[3]))
    } catch {
        return $null
    }
    $pre = [string[]]@()
    if ($Matches[4]) {
        $pre = [string[]]($Matches[4] -split '\.')
        foreach ($identifier in $pre) {
            if ($identifier -cmatch '^0[0-9]+$') { return $null }
        }
    }
    return [pscustomobject]@{ Core = $core; Pre = $pre }
}

# Compare-ReleaseVersion is semver's precedence, as release.go compares: -1, 0 or 1 as $a is older
# than, equal to or newer than $b. A pre-release sorts below its own X.Y.Z and above every lower one,
# numbers compare as numbers and below any word, words byte by byte: 0.25.0 < 1.0.0-rc.1 <
# 1.0.0-rc.2 < 1.0.0-rc.10 < 1.0.0.
function Compare-ReleaseVersion($a, $b) {
    for ($i = 0; $i -lt 3; $i++) {
        if ($a.Core[$i] -ne $b.Core[$i]) { if ($a.Core[$i] -lt $b.Core[$i]) { return -1 } else { return 1 } }
    }
    if ($a.Pre.Count -eq 0 -or $b.Pre.Count -eq 0) {
        if ($a.Pre.Count -eq $b.Pre.Count) { return 0 }
        if ($a.Pre.Count -eq 0) { return 1 } else { return -1 }
    }
    for ($i = 0; $i -lt $a.Pre.Count -and $i -lt $b.Pre.Count; $i++) {
        $x = $a.Pre[$i]
        $y = $b.Pre[$i]
        $xNumber = $x -cmatch '^[0-9]+$'
        $yNumber = $y -cmatch '^[0-9]+$'
        if ($xNumber -and $yNumber) {
            $xValue = [decimal]::Parse($x)
            $yValue = [decimal]::Parse($y)
            if ($xValue -ne $yValue) { if ($xValue -lt $yValue) { return -1 } else { return 1 } }
        } elseif ($xNumber) {
            return -1
        } elseif ($yNumber) {
            return 1
        } else {
            $order = [string]::CompareOrdinal($x, $y)
            if ($order -ne 0) { if ($order -lt 0) { return -1 } else { return 1 } }
        }
    }
    if ($a.Pre.Count -eq $b.Pre.Count) { return 0 }
    if ($a.Pre.Count -lt $b.Pre.Count) { return -1 } else { return 1 }
}

# Select-Release is the release the launcher's own check would offer an older launcher (release.go,
# offeredTo): the highest version among releases that are not drafts and not flagged prerelease -
# not the first in the listing, which is ordered by date. A suffixed tag (desktop-v1.0.0-rc.1) is
# chosen like any other: published unflagged it is a full release. GitHub's prerelease flag is the
# operator's switch, and a release he flags is never chosen.
function Select-Release($releases) {
    $chosen = $null
    $best = $null
    foreach ($release in @($releases)) {
        if ((Prop $release 'draft') -or (Prop $release 'prerelease')) { continue }
        $version = Get-ReleaseVersion "$(Prop $release 'tag_name')"
        if ($null -eq $version) { continue }
        if ($null -eq $best -or (Compare-ReleaseVersion $version $best) -gt 0) {
            $chosen = $release
            $best = $version
        }
    }
    return $chosen
}

# Test-LauncherReadsTag says whether an installed launcher can read $tag, and so find it with its own
# upgrade. A plain tag every launcher reads; a suffixed one only desktop-v1.0.0-rc.1 and later. An
# older launcher (0.25.0 and before) does not take a suffixed tag for a release at all: handed over
# to, its upgrade would say there is nothing newer, and nothing would be installed.
function Test-LauncherReadsTag([string]$exe, [string]$tag) {
    $version = Get-ReleaseVersion $tag
    if ($version.Pre.Count -eq 0) { return $true }
    # Windows PowerShell 5.1 turns a native program's stderr into a terminating error under Stop;
    # whatever the launcher says there, only the first word it prints decides.
    $saved = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        $said = (& $exe --version 2>$null | Out-String).Trim()
    } catch {
        $said = ''
    } finally {
        $ErrorActionPreference = $saved
    }
    $installed = Get-ReleaseVersion (($said -split '\s+')[0])
    return ($null -ne $installed) -and ((Compare-ReleaseVersion $installed (Get-ReleaseVersion 'desktop-v1.0.0-rc.1')) -ge 0)
}

# ConvertTo-WindowsArgument quotes one argument so the program's C runtime (CommandLineToArgvW
# rules) reads it back exactly: backslashes before a quote, and at the end before the closing quote,
# are doubled — a bare "C:\" would otherwise turn the closing quote into a literal one. The same
# algorithm is checked in desktop/installer_ps_test.go against those parsing rules; this PowerShell
# text itself has not been run.
function ConvertTo-WindowsArgument([string]$argument) {
    if ($argument -ne '' -and $argument -notmatch '[\s"]') { return $argument }
    $builder = New-Object System.Text.StringBuilder
    [void]$builder.Append('"')
    $slashes = 0
    foreach ($c in $argument.ToCharArray()) {
        if ($c -eq [char]'\') { $slashes++; continue }
        if ($c -eq [char]'"') {
            [void]$builder.Append('\' * ($slashes * 2 + 1)).Append('"')
        } else {
            [void]$builder.Append('\' * $slashes).Append($c)
        }
        $slashes = 0
    }
    [void]$builder.Append('\' * ($slashes * 2)).Append('"')
    return $builder.ToString()
}

# Run-Launcher runs a launcher on this console — its question and its progress straight to the
# window, not through this function's output — waits for it and returns its exit code. Start-Process
# joins the arguments with bare spaces, so each is quoted by the rules above first.
function Run-Launcher([string]$exe, [string[]]$arguments) {
    $quoted = ($arguments | ForEach-Object { ConvertTo-WindowsArgument $_ }) -join ' '
    $process = Start-Process -FilePath $exe -ArgumentList $quoted -NoNewWindow -Wait -PassThru
    return $process.ExitCode
}

# Test-ReleaseSignature checks SHA256SUMS.sig over "daedalus-release <tag>\n" + SHA256SUMS with one
# of $ReleaseKeys, through OpenSSL 3. Any doubt is a refusal.
function Test-ReleaseSignature([string]$tag, [string]$sums, [string]$sig, [string]$work) {
    if (-not (Test-Path $sig)) { Fail "$tag has no SHA256SUMS.sig, and this installer only installs signed releases. Nothing was installed." }
    # The first OpenSSL 3 found: the one on PATH, then the one Git for Windows ships. An older OpenSSL
    # on PATH (1.1.1 is still common) has no -rawin, and taking it would refuse every good signature.
    $candidates = @(Get-Command openssl -All -ErrorAction SilentlyContinue | ForEach-Object { $_.Source })
    if ($env:ProgramFiles) { $candidates += Join-Path $env:ProgramFiles 'Git\usr\bin\openssl.exe' }
    $opensslPath = $null
    foreach ($candidate in $candidates) {
        if (-not $candidate -or -not (Test-Path $candidate)) { continue }
        $saved = $ErrorActionPreference
        try {
            $ErrorActionPreference = 'Continue'
            $said = (& $candidate version 2>$null | Out-String)
        } catch {
            $said = ''
        } finally {
            $ErrorActionPreference = $saved
        }
        if ($said -match '^OpenSSL [3-9]\.') { $opensslPath = $candidate; break }
    }
    if (-not $opensslPath) { Fail 'Checking the release''s signature needs OpenSSL 3 (for example the one Git for Windows ships), which is not here. Nothing was installed.' }
    $message = Join-Path $work 'message'
    $header = [Text.Encoding]::ASCII.GetBytes("daedalus-release $tag`n")
    [IO.File]::WriteAllBytes($message, [byte[]]($header + [IO.File]::ReadAllBytes($sums)))
    $line = Get-Content $sig | Where-Object { $_ -and -not $_.StartsWith('untrusted comment:') } | Select-Object -First 1
    try { $raw = [Convert]::FromBase64String($line.Trim()) } catch { Fail 'SHA256SUMS.sig is not a signature. Nothing was installed.' }
    if ($raw.Length -ne 74 -or $raw[0] -ne 0x45 -or $raw[1] -ne 0x64) { Fail 'SHA256SUMS.sig is not an Ed25519 signature. Nothing was installed.' }
    $keyId = [BitConverter]::ToString($raw, 2, 8)
    $signature = Join-Path $work 'sig.bin'
    [IO.File]::WriteAllBytes($signature, [byte[]]$raw[10..73])
    foreach ($key in $ReleaseKeys) {
        $pub = [Convert]::FromBase64String($key)
        if ($pub.Length -ne 42 -or [BitConverter]::ToString($pub, 2, 8) -ne $keyId) { continue }
        $der = Join-Path $work 'key.der'
        [byte[]]$prefix = 0x30, 0x2a, 0x30, 0x05, 0x06, 0x03, 0x2b, 0x65, 0x70, 0x03, 0x21, 0x00
        [IO.File]::WriteAllBytes($der, [byte[]]($prefix + $pub[10..41]))
        # Windows PowerShell 5.1 promotes a native program's stderr to a terminating
        # error under Stop, even with redirection. OpenSSL writes failed verification
        # details there; its exit code, not that text, decides whether the key verifies.
        $savedAction = $ErrorActionPreference
        try {
            $ErrorActionPreference = 'Continue'
            & $opensslPath pkeyutl -verify -pubin -keyform DER -inkey $der -rawin -in $message -sigfile $signature *> $null
            $verifyExit = $LASTEXITCODE
        } finally {
            $ErrorActionPreference = $savedAction
        }
        if ($verifyExit -eq 0) {
            Write-Host "The release's signature verifies (key $keyId), for $tag."
            return
        }
        break
    }
    Fail "SHA256SUMS.sig does not verify with this installer's release key for $tag. Nothing was installed."
}

function Install-Daedalus {
    Set-StrictMode -Version 3
    $repo = if ($env:DAEDALUS_REPO) { $env:DAEDALUS_REPO } else { 'anchor-inference/daedalus' }
    $dir = if ($env:DAEDALUS_DIR) { $env:DAEDALUS_DIR } else { Join-Path (Get-Location) 'Daedalus' }
    $api = if ($env:DAEDALUS_RELEASES_API) { $env:DAEDALUS_RELEASES_API.TrimEnd('/') } else { "https://api.github.com/repos/$repo" }
    $downloads = if ($env:DAEDALUS_DOWNLOAD_BASE) { $env:DAEDALUS_DOWNLOAD_BASE.TrimEnd('/') } else { "https://github.com/$repo/releases/download" }
    if ($env:DAEDALUS_RELEASES_API -or $env:DAEDALUS_DOWNLOAD_BASE) {
        Write-Host "Using a release source other than GitHub's: $api / $downloads"
    }

    # Windows PowerShell 5.1 may still default to TLS 1.0, which GitHub refuses.
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

    $arch = $env:PROCESSOR_ARCHITECTURE
    if ($arch -ne 'AMD64' -and $arch -ne 'ARM64') { Fail "There is no build for $arch." }
    if ($arch -eq 'ARM64') { Write-Host 'There is no ARM64 build; the x86-64 one runs under emulation.' }
    $asset = 'daedalus-desktop-windows-amd64.zip'

    Write-Host "Looking for the newest desktop release of $repo..."
    $releases = Invoke-RestMethod -UseBasicParsing -Uri "$api/releases?per_page=30" -Headers @{ 'User-Agent' = 'daedalus-install' }
    $release = Select-Release $releases
    if (-not $release) { Fail "No desktop-v* release found in $repo." }
    $tag = $release.tag_name
    # DAEDALUS_CHOOSE_ONLY=1 prints the tag this would install and stops before anything is
    # downloaded or written: the release-choosing part alone, to check against the real listing.
    if ($env:DAEDALUS_CHOOSE_ONLY -eq '1') {
        Write-Host $tag
        return 0
    }

    New-Item -ItemType Directory -Force -Path $dir | Out-Null
    $target = (Resolve-Path $dir).Path
    $launcher = Join-Path $target 'daedalus-desktop.exe'
    $data = Join-Path $target 'data'
    # The per-user folder the application keeps its data in once an older installation's data\ has
    # been moved out of this folder.
    # The folder Windows calls %LOCALAPPDATA%, asked of .NET: the variable is unset when this runs
    # under pwsh on Linux or macOS (the tests do), and Join-Path refused a null path there. DoNotVerify,
    # because without it .NET answers an empty string for a folder that does not exist yet — a home
    # with no ~/.local/share — and Join-Path refused that too.
    $standard = Join-Path ([Environment]::GetFolderPath('LocalApplicationData', 'DoNotVerify')) 'Daedalus\data'
    $moved = (-not (Test-Path $data)) -and ((Test-Path (Join-Path $standard '.env')) -or (Test-Path (Join-Path $standard 'mode')))
    # The data folder the bridge below upgrades, when it has to: under a launcher too old for upgrade
    # (v0.12.0 and before), or one that has it but cannot read $tag (0.25.0 and before, for a
    # release candidate's tag). The launcher downloaded below does it then, after the same yes and
    # the same checked backup of the data, with the old launcher's files kept aside.
    $bridgeData = $null
    $bridgeWhy = ''
    if ($moved -and (Test-Path $launcher)) {
        $help = & $launcher --help 2>$null | Out-String
        if ($help -match '(?m)^  upgrade ') {
            if (Test-LauncherReadsTag $launcher $tag) {
                Write-Host "An installation with data in $standard runs from $target; handing over to its launcher's upgrade."
                return (Run-Launcher $launcher @('upgrade', '--data', $standard))
            }
            $bridgeData = $standard
            $bridgeWhy = "under a launcher that cannot read the tag $tag"
        }
    }

    if ($bridgeData) {
    } elseif ((Test-Path $data) -and (Test-Path $launcher)) {
        $help = & $launcher --help 2>$null | Out-String
        if ($help -match '(?m)^  upgrade ') {
            if (Test-LauncherReadsTag $launcher $tag) {
                Write-Host "An installation with data is already in $target; handing over to its launcher's upgrade."
                return (Run-Launcher $launcher @('upgrade', '--data', $data))
            }
            $bridgeWhy = "under a launcher that cannot read the tag $tag"
        } else {
            $bridgeWhy = 'under a launcher that predates upgrade'
        }
        $bridgeData = $data
    } elseif (Test-Path $data) {
        Fail "$data exists but there is no launcher beside it; not touching it."
    }
    if ($bridgeData) {
        $running = Get-Process -Name 'daedalus-desktop' -ErrorAction SilentlyContinue |
            Where-Object { $_.Path -and $_.Path.StartsWith($target, [StringComparison]::OrdinalIgnoreCase) }
        if ($running) { Fail "The launcher in $target is running; close it and run this again. Nothing was changed." }
    }

    $work = Join-Path ([IO.Path]::GetTempPath()) ("daedalus-install-" + [guid]::NewGuid())
    New-Item -ItemType Directory -Path $work | Out-Null
    try {
        $zip = Join-Path $work $asset
        $sums = Join-Path $work 'SHA256SUMS'
        Write-Host "Downloading $asset from $tag..."
        Invoke-WebRequest -UseBasicParsing -Uri "$downloads/$tag/$asset" -OutFile $zip
        Invoke-WebRequest -UseBasicParsing -Uri "$downloads/$tag/SHA256SUMS" -OutFile $sums
        # The signature: required, checked first, and left beside SHA256SUMS for the bridge.
        $sig = "$sums.sig"
        try {
            Invoke-WebRequest -UseBasicParsing -Uri "$downloads/$tag/SHA256SUMS.sig" -OutFile $sig
        } catch {
            if (Test-Path $sig) { Remove-Item $sig }
            Fail "Could not download SHA256SUMS.sig; not installing an unverified release."
        }
        # Compare this with the fingerprint published outside GitHub (SIGNING.md, the README).
        $sha = [Security.Cryptography.SHA256]::Create()
        $fingerprint = -join ($sha.ComputeHash([Text.Encoding]::ASCII.GetBytes(($ReleaseKeys -join "`n"))) | ForEach-Object { $_.ToString('x2') })
        Write-Host "Release key fingerprint (SHA-256 of the key line): $fingerprint"
        Test-ReleaseSignature $tag $sums $sig $work

        $line = Get-Content $sums | Where-Object { $_ -match "^([0-9a-fA-F]{64})\s+\*?$([regex]::Escape($asset))$" } | Select-Object -First 1
        if (-not $line) { Fail "SHA256SUMS does not mention $asset." }
        $expected = ($line -split '\s+')[0].ToLowerInvariant()
        # .NET rather than Get-FileHash: Windows PowerShell started from a pwsh 7 inherits a module path
        # its own Utility module does not load from, and there Get-FileHash did not exist at all.
        $stream = [IO.File]::OpenRead($zip)
        try {
            $actual = -join ($sha.ComputeHash($stream) | ForEach-Object { $_.ToString('x2') })
        } finally {
            $stream.Dispose()
        }
        if ($actual -ne $expected) { Fail 'The download does not match its checksum; not installing it.' }
        Write-Host 'Checksum matches.'

        # Every entry is checked before anything is unpacked: a name that is rooted, has a drive, or
        # climbs out with .. is refused, whichever PowerShell version would otherwise unpack it.
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        $archive = [IO.Compression.ZipFile]::OpenRead($zip)
        try {
            foreach ($entry in $archive.Entries) {
                $name = $entry.FullName -replace '\\', '/'
                if ($name.StartsWith('/') -or $name.Contains(':') -or ($name -split '/') -contains '..') {
                    Fail "The archive holds '$($entry.FullName)', which is not a plain relative path; not installing it."
                }
            }
        } finally {
            $archive.Dispose()
        }
        $staged = Join-Path $work 'new'
        # The same reason as the hash above: Expand-Archive lives in a script module that the same
        # module path can hide, and every entry was already checked against climbing out.
        [IO.Compression.ZipFile]::ExtractToDirectory($zip, $staged)
        if (-not (Test-Path (Join-Path $staged 'daedalus-desktop.exe'))) { Fail 'The archive has no daedalus-desktop.exe.' }

        if ($bridgeData) {
            # This script replaces nothing over an installation with data. The new launcher does it, and
            # changes nothing when it cannot back up first (Docker mode, for now) or is not told yes.
            Write-Host "An installation with data is already in $target, $bridgeWhy."
            Write-Host "The $tag launcher will upgrade it, keeping the data and the launcher from before so that a failure puts both back."
            $bridgeArgs = @('upgrade', '--bridge', '--root', $target, '--data', $bridgeData, '--archive', $zip, '--sums', $sums)
            if ($env:DAEDALUS_UPGRADE_YES -eq '1') { $bridgeArgs += '--yes' }
            return (Run-Launcher (Join-Path $staged 'daedalus-desktop.exe') $bridgeArgs)
        }

        # A launcher with no data beside it has never been run: nothing to back up. Its files are still
        # moved aside, not deleted.
        if (Test-Path $launcher) {
            $kept = Join-Path $target (".daedalus-upgrade\installer-" + (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ'))
            New-Item -ItemType Directory -Force -Path $kept | Out-Null
            # Whatever the new archive brings is moved aside where it already stands: the launcher and its
            # daemons, and since the application came with it, the application's own files too.
            $items = @(Get-ChildItem -Path $staged | ForEach-Object { $_.Name }) + @('daedalus-desktop.exe', 'ptyd.exe', 'browserd.exe', 'deskd.exe', 'tunneld.exe', 'miniapp-dist', 'browser-extension')
            foreach ($item in ($items | Select-Object -Unique)) {
                if ($item -eq 'data' -or $item -eq '.daedalus-upgrade') { continue }
                $path = Join-Path $target $item
                if ((Test-Path $path) -and -not (Test-Path (Join-Path $kept $item))) { Move-Item -Path $path -Destination $kept }
            }
            Write-Host "The previous launcher's files are in $kept."
        }
        Get-ChildItem -Path $staged | ForEach-Object { Move-Item -Path $_.FullName -Destination $target }
    } finally {
        Remove-Item -Recurse -Force -Path $work -ErrorAction SilentlyContinue
    }

    Write-Host ''
    Write-Host "Installed $tag into $target."
    $application = Join-Path $target 'Daedalus.exe'
    if (Test-Path $application) {
        Write-Host "Open it:  & '$application'  (or double-click Daedalus.exe in that folder)"
    } else {
        Write-Host "Run it:  & '$launcher'"
    }
    Write-Host 'The executable is not signed, so SmartScreen warns once: More info, then Run anyway.'
    Write-Host 'Its data, the downloaded runtime and the local state live in %LOCALAPPDATA%\Daedalus;'
    Write-Host '`daedalus-desktop.exe uninstall` removes the runtime and the local state.'
        return 0
}

$code = 1
try {
    # The last value is the status; anything else a step let slip into the output is not.
    $code = @(Install-Daedalus)[-1]
} catch {
    Write-Host $_.Exception.Message -ForegroundColor Red
    $code = 1
}
$global:LASTEXITCODE = $code
if ($PSCommandPath) { exit $code }
