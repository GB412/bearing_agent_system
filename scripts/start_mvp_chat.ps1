[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$Resources,
    [Parameter(Mandatory=$true)][string]$ReferenceData,
    [Parameter(Mandatory=$true)][string]$SearchConfig,
    [string]$Catalog = '.bearing_agent/robas_catalog.json',
    [string]$Runs = '.bearing_agent/runs',
    [string]$Session = 'mvp-demo',
    [string]$Model = 'deepseek-chat'
)
$ErrorActionPreference = 'Stop'
$taskRepo = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $taskRepo
$env:PYTHONUTF8 = '1'
$taskHadKey = [bool]$env:DEEPSEEK_API_KEY
try {
    if (-not $taskHadKey) {
        $taskSecret = Read-Host 'DeepSeek API key (not saved)' -AsSecureString
        $env:DEEPSEEK_API_KEY = [System.Net.NetworkCredential]::new('', $taskSecret).Password
    }
    & "$taskRepo/.venv/Scripts/python.exe" -m bearing_agent_system.chat_cli `
        --model $Model --session $Session --search-config $SearchConfig --runs $Runs `
        --resources $Resources --reference-data $ReferenceData --catalog $Catalog --max-tools 12
} finally {
    if (-not $taskHadKey) { Remove-Item Env:DEEPSEEK_API_KEY -ErrorAction SilentlyContinue }
}
