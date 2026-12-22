# Agnes API helper (PowerShell + .NET HttpClient; works where node/python TLS is blocked).
# Usage: powershell -NoProfile -ExecutionPolicy Bypass -File agnes.ps1 -Model <model> -PromptFile <utf8.txt> -OutFile <resp.json> [-TimeoutSec 300] [-ExtraJson <file>] [-Url <endpoint>] [-RawBody <utf8.json>]
param(
  [string]$Model = "",
  [string]$PromptFile = "",
  [Parameter(Mandatory=$true)][string]$OutFile,
  [int]$TimeoutSec = 300,
  [string]$ExtraJson = "",
  [string]$Url = "",
  [string]$RawBody = ""
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Net.Http
$key = $env:AGNES_API_KEY
if (-not $key) {
  $keyFile = Join-Path $PSScriptRoot 'agnes.key'
  if (Test-Path $keyFile) { $key = ([IO.File]::ReadAllText($keyFile, [Text.Encoding]::UTF8)).Trim() }
}
if (-not $key) { Write-Output 'ERR AGNES_API_KEY is not set (env or src/motioncomic/agnes.key)'; exit 2 }
if (-not $Url) {
  $Url = $env:AGNES_BASE_URL
  if (-not $Url) { $Url = 'https://apihub.agnes-ai.com/v1/chat/completions' }
}
$utf8 = New-Object Text.UTF8Encoding($false)

if ($RawBody) {
  $json = [IO.File]::ReadAllText($RawBody, [Text.Encoding]::UTF8)
} else {
  $prompt = [IO.File]::ReadAllText($PromptFile, [Text.Encoding]::UTF8)
  $payload = [ordered]@{
    model    = $Model
    messages = @(@{ role = 'user'; content = $prompt })
  }
  if ($ExtraJson) {
    $extra = [IO.File]::ReadAllText($ExtraJson, [Text.Encoding]::UTF8) | ConvertFrom-Json
    foreach ($p in $extra.PSObject.Properties) { $payload[$p.Name] = $p.Value }
  }
  $json = $payload | ConvertTo-Json -Depth 12 -Compress
}

$client = New-Object System.Net.Http.HttpClient
$client.Timeout = [TimeSpan]::FromSeconds($TimeoutSec)
$client.DefaultRequestHeaders.Authorization = New-Object System.Net.Http.Headers.AuthenticationHeaderValue('Bearer', $key)
$content = New-Object System.Net.Http.StringContent($json, [Text.Encoding]::UTF8, 'application/json')
$sw = [Diagnostics.Stopwatch]::StartNew()
try {
  $resp = $client.PostAsync($Url, $content).GetAwaiter().GetResult()
  $body = $resp.Content.ReadAsStringAsync().GetAwaiter().GetResult()
  [IO.File]::WriteAllText($OutFile, $body, $utf8)
  Write-Output "HTTP $([int]$resp.StatusCode) $([math]::Round($sw.Elapsed.TotalSeconds,1))s -> $OutFile ($($body.Length) chars)"
} catch {
  Write-Output "ERR $($_.Exception.Message) ($([math]::Round($sw.Elapsed.TotalSeconds,1))s)"
  exit 2
}
