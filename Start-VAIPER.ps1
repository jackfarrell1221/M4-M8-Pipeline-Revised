param([int] $Port = 8876)

$ErrorActionPreference = 'Stop'
$project = $PSScriptRoot
$python = Join-Path $project '.venv\Scripts\python.exe'
$localHome = Join-Path $project 'runs\local-llm'
$runtime = Join-Path $localHome 'runtime\llama-server.exe'
$model = Join-Path $localHome 'qwen2.5-3b-instruct-q4_k_m.gguf'
$provider = $env:VAIPER_LLM_PROVIDER

if (-not (Test-Path -LiteralPath $python)) {
    throw 'Install dependencies with uv sync --locked --extra cad --extra cae --extra ui.'
}
if (-not $provider -and (Test-Path -LiteralPath $runtime) -and (Test-Path -LiteralPath $model)) {
    $keyPath = Join-Path $localHome 'endpoint.key'
    if (-not (Test-Path -LiteralPath $keyPath)) {
        [IO.File]::WriteAllText($keyPath, [Guid]::NewGuid().ToString('N'))
    }
    $key = [IO.File]::ReadAllText($keyPath).Trim()
    $endpoint = 'http://127.0.0.1:8899'
    try {
        $null = Invoke-RestMethod "$endpoint/v1/models" -Headers @{Authorization = "Bearer $key"} -TimeoutSec 2
    } catch {
        if ($_.Exception.Response) { throw 'Port 8899 is already serving a different model endpoint.' }
        $runtimeSettings = @{
            FilePath = $runtime
            WorkingDirectory = Split-Path $runtime
            WindowStyle = 'Hidden'
            ArgumentList = @('-m', ('"{0}"' -f $model), '--alias', 'vaiper-local', '--host', '127.0.0.1',
                '--port', '8899', '--ctx-size', '8192', '--parallel', '1', '--n-gpu-layers', '99', '--no-ui',
                '--api-key-file', ('"{0}"' -f $keyPath))
            RedirectStandardOutput = Join-Path $localHome 'model.log'
            RedirectStandardError = Join-Path $localHome 'model-error.log'
            PassThru = $true
        }
        $modelProcess = Start-Process @runtimeSettings
        Write-Host "Starting the local model (PID $($modelProcess.Id))."
    }
    $env:VAIPER_LLM_PROVIDER = 'local'
    $env:VAIPER_LLM_BASE_URL = "$endpoint/v1"
    $env:VAIPER_LLM_MODEL = 'vaiper-local'
    $env:VAIPER_LLM_API_KEY = $key
}
Push-Location -LiteralPath $project
try {
    & $python -u -m workbench.server --port $Port
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
