# SPDX-License-Identifier: Apache-2.0
#
# Install the `mirror` command on Windows 11 (x64). Windows is experimental: see
# https://mirrordimensions.com/docs/windows/ before relying on it.
#
#   irm https://mirrordimensions.com/install.ps1 | iex
#
# or, to read it first:
#
#   irm https://mirrordimensions.com/install.ps1 -OutFile install.ps1
#   notepad install.ps1
#   powershell -ExecutionPolicy Bypass -File install.ps1
#
# What it does, and nothing else:
#   1. finds the newest published release of MirrorDimensions on GitHub (or the one you name);
#   2. downloads that release's package and checks it against the release's checksums;
#   3. downloads uv, the Python tool installer, if this computer has none, and checks it
#      against the checksum written below;
#   4. installs `mirror` for your user with `uv tool install`;
#   5. asks this computer whether it can hold an engine (`mirror engine preflight`), which
#      changes nothing.
#
# It needs no administrator rights, writes only under your user folder, and does not create
# the engine: that is yours to start, with `mirror engine setup`.
#
# Settings, as environment variables:
#   MIRROR_VERSION       the release to install, such as 1.0.0 (default: the newest)
#   MIRROR_NO_PREFLIGHT  set to 1 to skip step 5
#   MIRROR_RELEASE_BASE  where to fetch the release's files from, for testing this script;
#                        needs MIRROR_VERSION
#   HTTPS_PROXY          honoured by the downloads uv makes; Windows' own proxy settings are
#                        used for the rest
#
# The source of this script is scripts/install.ps1 in
# https://github.com/mirrordimensions/mirrordimensions

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'  # the progress bar slows downloads many times over

$Repo = 'mirrordimensions/mirrordimensions'
$Site = 'https://mirrordimensions.com'

# uv, pinned: the version and its archive's checksum, as its publisher lists them at
# https://github.com/astral-sh/uv/releases. Change both together.
$UvVersion = '0.13.13'
$UvSha = 'b656d0fee47bfac6d2656743c74131b248aaadcfa7359fa0b0c05b07d8ed576a'

function Step([string]$Text) { Write-Host ''; Write-Host "==> $Text" }

function Fail([string]$What, [string[]]$More = @()) {
    $text = "install.ps1: $What"
    foreach ($line in $More) { $text += "`n  $line" }
    throw $text
}

function Fetch([string]$Url, [string]$Out) {
    try {
        Invoke-WebRequest -Uri $Url -OutFile $Out -UseBasicParsing
    } catch {
        Fail "Could not download $Url" @(
            "$($_.Exception.Message)",
            "If your network replaces certificates or blocks downloads, see $Site/docs/restricted-networks/"
        )
    }
}

function Verify([string]$File, [string]$Expected, [string]$What) {
    $got = (Get-FileHash -Algorithm SHA256 -Path $File).Hash.ToLowerInvariant()
    if ($got -ne $Expected.ToLowerInvariant()) {
        Fail "The checksum of $What is not the one expected." @(
            "expected $Expected", "got      $got",
            'Nothing was installed. The download may have been changed on the way: try again',
            "on another network, or see $Site/docs/restricted-networks/"
        )
    }
}

# The checksum SHA256SUMS lists for a file name, or nothing.
function Listed([string]$Sums, [string]$Name) {
    foreach ($line in Get-Content -Path $Sums) {
        $parts = $line -split '\s+', 2
        if ($parts.Count -eq 2 -and $parts[1].TrimStart('*') -eq $Name) { return $parts[0] }
    }
    return ''
}

function Newest-Release {
    try {
        $request = [System.Net.WebRequest]::Create("https://github.com/$Repo/releases/latest")
        $request.Method = 'HEAD'
        $response = $request.GetResponse()
        $where = $response.ResponseUri.AbsoluteUri
        $response.Close()
    } catch {
        Fail 'Could not ask GitHub for the newest release.' @(
            "$($_.Exception.Message)", "See $Site/docs/restricted-networks/"
        )
    }
    if ($where -match '/releases/tag/v(.+)$') { return $Matches[1] }
    Fail 'MirrorDimensions has no published release yet.' @(
        "Install it from the source instead: $Site/docs/getting-started/"
    )
}

function Install-Mirror {
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    if ($env:PROCESSOR_ARCHITECTURE -ne 'AMD64') {
        Fail "This computer's processor is $($env:PROCESSOR_ARCHITECTURE)." @(
            'MirrorDimensions runs on Windows 11 x64.', "See $Site/docs/platforms/"
        )
    }

    $version = "$($env:MIRROR_VERSION)".TrimStart('v')
    if ($env:MIRROR_RELEASE_BASE) {
        if (-not $version) { Fail 'MIRROR_RELEASE_BASE needs MIRROR_VERSION as well.' }
        $base = $env:MIRROR_RELEASE_BASE.TrimEnd('/')
    } else {
        if (-not $version) { $version = Newest-Release }
        $base = "https://github.com/$Repo/releases/download/v$version"
    }

    $work = Join-Path ([System.IO.Path]::GetTempPath()) ("mirror-install-" + [System.Guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $work | Out-Null
    try {
        Step "Downloading MirrorDimensions $version"
        $sums = Join-Path $work 'SHA256SUMS'
        Fetch "$base/SHA256SUMS" $sums
        $wheel = "mirrordimensions-$version-py3-none-any.whl"
        $expected = Listed $sums $wheel
        if (-not $expected) {
            Fail "Release $version lists no package named $wheel." @(
                "Name another release with MIRROR_VERSION, or see https://github.com/$Repo/releases"
            )
        }
        $package = Join-Path $work $wheel
        Fetch "$base/$wheel" $package
        Verify $package $expected 'the package'
        Write-Host "The package matches the release's checksum."

        # The versions of everything the package needs, as the release was tested with them.
        $constraints = ''
        $expected = Listed $sums 'constraints.txt'
        if ($expected) {
            $constraints = Join-Path $work 'constraints.txt'
            Fetch "$base/constraints.txt" $constraints
            Verify $constraints $expected 'the list of versions'
        }

        $found = Get-Command uv -ErrorAction SilentlyContinue
        if ($found) {
            $uv = $found.Source
            Write-Host "Using the uv already here: $uv"
        } else {
            Step "Downloading uv $UvVersion, which installs Python programs"
            $archive = Join-Path $work 'uv.zip'
            Fetch "https://github.com/astral-sh/uv/releases/download/$UvVersion/uv-x86_64-pc-windows-msvc.zip" $archive
            Verify $archive $UvSha 'uv'
            $unpacked = Join-Path $work 'uv'
            Expand-Archive -Path $archive -DestinationPath $unpacked
            $bin = Join-Path $HOME '.local\bin'
            New-Item -ItemType Directory -Force -Path $bin | Out-Null
            Get-ChildItem -Path $unpacked -Recurse -Filter 'uv*.exe' | Copy-Item -Destination $bin -Force
            $uv = Join-Path $bin 'uv.exe'
            Write-Host "uv is in $bin"
        }

        Step 'Installing the mirror command'
        $words = @('tool', 'install', '--force', $package)
        if ($constraints) { $words += @('--constraints', $constraints) }
        # A company network that replaces certificates: use the ones this computer trusts.
        # The option's name depends on uv's version.
        $help = (& $uv tool install --help 2>$null) -join "`n"
        if ($help -match '--system-certs') { $words += '--system-certs' }
        elseif ($help -match '--native-tls') { $words += '--native-tls' }
        & $uv @words
        if ($LASTEXITCODE -ne 0) {
            Fail 'uv could not install the package.' @(
                'What it printed above says why.',
                "On a company network, see $Site/docs/restricted-networks/"
            )
        }

        $tools = (& $uv tool dir --bin).Trim()
        $mirror = Join-Path $tools 'mirror.exe'
        if (-not (Test-Path $mirror)) { Fail "The install finished, but $mirror is not there." }
        Write-Host "Installed: $(& $mirror --version)"

        if ($env:MIRROR_NO_PREFLIGHT -ne '1') {
            Step 'Can this computer hold an engine? (nothing is changed)'
            & $mirror engine preflight
        }

        Step 'Done'
        if (($env:PATH -split ';') -notcontains $tools) {
            Write-Host "$tools is not on your PATH yet. Add it for new windows with:"
            Write-Host "  & `"$uv`" tool update-shell"
            Write-Host ''
        }
        Write-Host 'Windows is experimental. Next, read the Windows guide, then create the engine:'
        Write-Host "  $Site/docs/windows/"
        Write-Host '  mirror engine setup --experimental'
        Write-Host '  mirror engine check'
        Write-Host 'To update later, run this script again. To remove it: uv tool uninstall mirrordimensions'
    } finally {
        Remove-Item -Recurse -Force -Path $work -ErrorAction SilentlyContinue
    }
}

# Everything above is definitions: nothing runs until the whole script has arrived.
Install-Mirror
