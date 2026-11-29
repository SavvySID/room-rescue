param(
    [string] $CacheDir = (Join-Path $env:LOCALAPPDATA "RoomRescue\models"),
    [ValidateRange(1, 65535)] [int] $Port = 18981,
    [switch] $DownloadOnly
)
$ErrorActionPreference = "Stop"
$endpoint = "http://127.0.0.1:$Port"
function Test-ModelReady {
    try {
        $models = Invoke-RestMethod "$endpoint/v1/models" -TimeoutSec 2
        return ($models.data.id -contains "room-rescue-qwen")
    } catch { return $false }
}
if (!$DownloadOnly -and (Test-ModelReady)) {
    Write-Output "Room Rescue model is already running at $endpoint"
    return
}
if (!$DownloadOnly -and (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)) {
    throw "Port $Port is already in use. Choose another port or stop its owner."
}

$CacheDir = (New-Item -ItemType Directory -Force -Path $CacheDir).FullName
function Get-VerifiedFile([string] $Name, [string] $Url, [string] $Digest) {
    $target = Join-Path $CacheDir $Name
    if (Test-Path -LiteralPath $target) {
        if ((Get-FileHash -LiteralPath $target).Hash -ne $Digest) {
            throw "Unexpected SHA256 for cached $Name. Check the file and remove it to retry."
        }
        return $target
    }
    $temp = "$target.$PID.partial"
    try {
        [Console]::Error.WriteLine("Downloading $Name")
        & curl.exe --fail --retry 2 --location --silent --show-error --output $temp $Url
        if ($LASTEXITCODE -ne 0) { throw "Download failed for $Name." }
        if ((Get-FileHash -LiteralPath $temp).Hash -ne $Digest) { throw "SHA256 mismatch for $Name." }
        Move-Item -LiteralPath $temp -Destination $target
    } finally {
        if (Test-Path -LiteralPath $temp) { Remove-Item -LiteralPath $temp }
    }
    return $target
}
$zip = Get-VerifiedFile "llama-b12845-vulkan.zip" `
    "https://github.com/ggml-org/llama.cpp/releases/download/b12845/llama-b12845-bin-win-vulkan-x64.zip" `
    "b285c881a21883a3aa61687c2b09046c54dfd423137f35b2cca651936c422693"
$weights = Get-VerifiedFile "qwen2.5-1.5b-instruct-q4_k_m.gguf" `
    "https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF/resolve/91cad51170dc346986eccefdc2dd33a9da36ead9/qwen2.5-1.5b-instruct-q4_k_m.gguf" `
    "6a1a2eb6d15622bf3c96857206351ba97e1af16c30d7a74ee38970e434e9407e"
$bin = Join-Path $CacheDir "b12845"
$server = Join-Path $bin "llama-server.exe"
if (!(Test-Path -LiteralPath $server)) {
    Expand-Archive -LiteralPath $zip -DestinationPath $bin -Force
}
if ($DownloadOnly) {
    Write-Output $CacheDir
    return
}
$log = Join-Path $CacheDir "server-$Port.log"
$serverArgs = @("-m", ('"' + $weights + '"'), "--alias", "room-rescue-qwen",
    "--host", "127.0.0.1", "--port", $Port, "-c", "4096", "-np", "1", "-ngl", "99",
    "--offline", "--no-ui", "--no-agent", "--cors-origins", "http://127.0.0.1:$Port",
    "--log-file", ('"' + $log + '"'))
$proc = Start-Process -FilePath $server -ArgumentList $serverArgs -WorkingDirectory $bin `
    -WindowStyle Hidden -PassThru
for ($i = 0; $i -lt 90; $i++) {
    if ($proc.HasExited) { throw "Model exited during startup. See $log" }
    if (Test-ModelReady) {
        Write-Output "Model ready at $endpoint (PID $($proc.Id)). Stop this model with: Stop-Process -Id $($proc.Id)"
        return
    }
    Start-Sleep -Milliseconds 500
}
$proc.Kill()
throw "Model startup timed out. See $log"
