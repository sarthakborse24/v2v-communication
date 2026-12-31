param([ValidateRange(1024,65535)][int]$Port=8766)
$ErrorActionPreference = 'Stop'
$endpoint = "http://127.0.0.1:$Port/"
function Test-V2XDashboard {
    try {
        $page = Invoke-WebRequest -UseBasicParsing -Uri $endpoint -TimeoutSec 1
        return $page.Content -match '<title>V2X / Traffic lab</title>'
    } catch { return $false }
}
if (Test-V2XDashboard) {
    Start-Process -FilePath $endpoint
    return
}
$candidates = @("$PSScriptRoot\.venv\Scripts\python.exe")
$candidates += @(Get-ChildItem -Path "$HOME\.pyenv\pyenv-win\versions\*\python.exe" -ErrorAction SilentlyContinue |
    Sort-Object FullName -Descending | Select-Object -ExpandProperty FullName)
$candidates += @((Get-Command python.exe -ErrorAction SilentlyContinue).Source)
foreach ($candidate in $candidates) {
    if (!$candidate -or !(Test-Path -LiteralPath $candidate) -or $candidate -like '*WindowsApps*') { continue }
    & $candidate -c "import sys,simpy,scipy,asn1tools,pydantic,cryptography,loguru,yaml; assert sys.version_info >= (3,11)" 2>$null
    if ($LASTEXITCODE -ne 0) { continue }
    $worker = Start-Process -FilePath $candidate -WorkingDirectory $PSScriptRoot -ArgumentList @('main.py','--dashboard','--port',$Port) -WindowStyle Hidden -PassThru
    for ($i=0; $i -lt 30; $i++) {
        if ($worker.HasExited) { break }
        if (Test-V2XDashboard) {
            Write-Output "Dashboard PID $($worker.Id). Stop with Stop-Process -Id $($worker.Id)"
            Start-Process -FilePath $endpoint
            return
        }
        Start-Sleep -Milliseconds 300
    }
    throw 'The dashboard did not start. Run python main.py --dashboard in a terminal to see details.'
}
throw 'Install Python 3.11+ and the dependencies listed in requirements.txt.'
