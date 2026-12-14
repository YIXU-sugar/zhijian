$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$env:PAPER_DATA_DIR = Join-Path $root 'data\private'
$env:PYTHONUTF8 = '1'

# API keys: use current process values, fall back to Machine scope.
foreach ($name in 'DEEPSEEK_API_KEY', 'GLM_API_KEY') {
    if (-not [Environment]::GetEnvironmentVariable($name, 'Process')) {
        $v = [Environment]::GetEnvironmentVariable($name, 'Machine')
        if ($v) { [Environment]::SetEnvironmentVariable($name, $v, 'Process') }
    }
}
$envFile = Join-Path $root '.env'
if (Test-Path $envFile) {
    Get-Content $envFile | Where-Object { $_ -match '=' -and $_ -notmatch '^\s*#' } | ForEach-Object {
        $k, $v = $_ -split '=', 2
        [Environment]::SetEnvironmentVariable($k.Trim(), $v.Trim(), 'Process')
    }
}

$py = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path $py)) {
    Write-Output "Interpreter not found: $py - create .venv first (see README)."
    exit 1
}

# Skip restart when already listening, to avoid two workers / port conflicts.
$listening = $false
try {
    $client = [System.Net.Sockets.TcpClient]::new()
    $client.Connect('127.0.0.1', 8002)
    $client.Close()
    $listening = $true
} catch { }

if ($listening) {
    Write-Output 'zhijian already running at http://127.0.0.1:8002, skipping.'
    exit 0
}

$web = Start-Process -FilePath $py -ArgumentList '-u', '-m', 'zhijian', 'web' -WorkingDirectory $root -WindowStyle Hidden -PassThru
$worker = Start-Process -FilePath $py -ArgumentList '-u', '-m', 'zhijian', 'worker' -WorkingDirectory $root -WindowStyle Hidden -PassThru
Write-Output "zhijian web(pid=$($web.Id)) + worker(pid=$($worker.Id)) started at http://127.0.0.1:8002"
