# Keep changes to the caller's preferences and variables local to this script block.
& {
    $ErrorActionPreference = 'Stop'
    $base = $env:AUSTERE_RELEASE_URL
    if (-not $base) { $base = 'https://github.com/wybiacx/Austere/releases/latest/download' }
    $base = $base.TrimEnd('/')
    if ($base -notmatch '^(https://|file:///)') { throw 'Expected an HTTPS or local file release URL.' }

    function Save-AustereAsset([string] $Url, [string] $Target) {
        if ($Url.StartsWith('file:///')) {
            Copy-Item -LiteralPath ([uri]$Url).LocalPath -Destination $Target
        } else {
            Invoke-WebRequest -UseBasicParsing -Uri $Url -OutFile $Target
        }
    }

    $tmp = Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString())
    New-Item -ItemType Directory -Path $tmp | Out-Null
    try {
        $manifest = Join-Path $tmp 'austere.sha256'
        Save-AustereAsset "$base/austere.sha256" $manifest
        $line = (Get-Content -LiteralPath $manifest -Raw).Trim()
        if ($line -notmatch '^([0-9a-f]{64}) +(austere-[0-9]+\.[0-9]+\.[0-9]+-py3-none-any\.whl)$') {
            throw 'Invalid release manifest.'
        }
        $expected = $Matches[1]
        $name = $Matches[2]
        $wheel = Join-Path $tmp $name
        Save-AustereAsset "$base/$name" $wheel
        if ((Get-FileHash -LiteralPath $wheel -Algorithm SHA256).Hash -ne $expected) {
            throw 'Wheel checksum mismatch. Installation stopped.'
        }

        $uv = (Get-Command uv.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1).Source
        if (-not $uv) {
            $uv = Join-Path $HOME '.local\bin\uv.exe'
            if (-not (Test-Path -LiteralPath $uv)) {
                $installer = Join-Path $tmp 'uv.ps1'
                Save-AustereAsset 'https://astral.sh/uv/0.10.8/install.ps1' $installer
                $oldDir = $env:UV_INSTALL_DIR
                $oldNoModify = $env:UV_NO_MODIFY_PATH
                try {
                    $env:UV_INSTALL_DIR = Split-Path $uv
                    $env:UV_NO_MODIFY_PATH = '1'
                    & ([scriptblock]::Create((Get-Content -LiteralPath $installer -Raw)))
                } finally {
                    $env:UV_INSTALL_DIR = $oldDir
                    $env:UV_NO_MODIFY_PATH = $oldNoModify
                }
            }
        }
        & $uv tool install --no-config --python 3.12 $wheel
        if ($LASTEXITCODE) { throw 'Check access to Python downloads and your package index, then retry.' }
        $bin = & $uv tool dir --bin --no-config
        if ($LASTEXITCODE) { throw 'Could not locate the uv tool directory.' }
        & (Join-Path $bin 'austere.exe') --version
        if ($LASTEXITCODE) { throw 'Austere failed its startup check.' }
        if ($bin -notin ($env:PATH -split ';')) {
            & $uv tool update-shell --no-config
            if ($LASTEXITCODE) { Write-Warning "Add $bin to your user PATH." }
            $env:PATH = "$bin;$env:PATH"
        }
        Write-Host 'Run austere in your project to start.'
    } finally {
        Remove-Item -LiteralPath $tmp -Recurse -Force
    }
}
