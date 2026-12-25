$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Py = Join-Path $Root ".venv\Scripts\python.exe"
$Ngrok = Join-Path $Root ".venv\Scripts\ngrok.exe"
$EnvLine = Get-Content (Join-Path $Root ".env") | Where-Object { $_ -match "^PUBLIC_URL=" } | Select-Object -First 1
$Domain = if ($EnvLine) { ([uri]($EnvLine -replace "^PUBLIC_URL=","").Trim()).Host } else { "" }

$uv = Start-Process -FilePath $Py -ArgumentList "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8080" -WorkingDirectory $Root -NoNewWindow -RedirectStandardOutput (Join-Path $Root "server.out.log") -RedirectStandardError (Join-Path $Root "server.err.log") -PassThru
try {
    $env:http_proxy = ""
    $env:https_proxy = ""
    $env:all_proxy = ""
    if ($Domain) { & $Ngrok http 8080 "--url=$Domain" } else { & $Ngrok http 8080 }
} finally {
    if ($uv -and -not $uv.HasExited) {
        Stop-Process -Id $uv.Id -Force
    }
}
