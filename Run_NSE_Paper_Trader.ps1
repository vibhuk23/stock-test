$ErrorActionPreference = 'Stop'

$folder = $PSScriptRoot
$serverScript = Join-Path $folder 'nse_live.py'
$uiUrl = 'http://127.0.0.1:8765/'
$dataUrl = 'http://127.0.0.1:8765/data'

if (-not (Test-Path -LiteralPath $serverScript -PathType Leaf)) {
    throw "Cannot find nse_live.py in $folder"
}

function Get-FeedState {
    try {
        return Invoke-RestMethod -Uri $dataUrl -TimeoutSec 3
    }
    catch {
        return $null
    }
}

$state = Get-FeedState
if ($null -eq $state) {
    $python = Get-Command 'python.exe' -CommandType Application -ErrorAction SilentlyContinue
    $useLauncher = $false
    if ($null -eq $python) {
        $python = Get-Command 'py.exe' -CommandType Application -ErrorAction SilentlyContinue
        $useLauncher = $true
    }
    if ($null -eq $python) {
        throw 'Python was not found. Install Python or add python.exe to PATH.'
    }

    $quotedScript = '"' + $serverScript + '"'
    $arguments = if ($useLauncher) { @('-3', $quotedScript) } else { @($quotedScript) }
    Start-Process -FilePath $python.Source -ArgumentList $arguments -WorkingDirectory $folder
    Write-Host 'Started the NSE feed. Waiting for fresh indices and option chains...'
}
else {
    Write-Host 'Using the NSE feed already running on port 8765.'
}

$deadline = (Get-Date).AddSeconds(90)
$ready = $false
while ((Get-Date) -lt $deadline) {
    $state = Get-FeedState
    if ($null -ne $state -and $state.ok -and
        $state.indices.Count -ge 4 -and $state.chains.Count -ge 4) {
        $ageMs = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() - [long]$state.ts
        if ($ageMs -ge 0 -and $ageMs -lt 45000) {
            $ready = $true
            break
        }
    }
    Start-Sleep -Seconds 2
}

if (-not $ready) {
    throw 'The feed did not provide fresh data within 90 seconds. Check the nse_live.py console for errors.'
}

Start-Process -FilePath $uiUrl
Write-Host 'NSE data is ready. Opened the paper trader in your browser.'
