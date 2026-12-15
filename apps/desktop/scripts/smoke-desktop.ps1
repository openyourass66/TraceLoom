#Requires -Version 7.0
param([Parameter(Mandatory=$true)][string]$DesktopExe)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
function Wait-Until([scriptblock]$Check, [int]$Seconds, [string]$Failure) {
    $deadline = [DateTime]::UtcNow.AddSeconds($Seconds)
    do {
        $result = & $Check
        if ($result) { return $result }
        Start-Sleep -Milliseconds 300
    } until ([DateTime]::UtcNow -ge $deadline)
    throw $Failure
}
function Has-Status($Window, [string]$Label) {
    $Window.Refresh()
    if ($Window.HasExited -or $Window.MainWindowHandle -eq 0) { return $false }
    $root = [Windows.Automation.AutomationElement]::FromHandle($Window.MainWindowHandle)
    $filter = [Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::NameProperty, $Label)
    $null -ne $root.FindFirst([Windows.Automation.TreeScope]::Descendants, $filter)
}
function Find-Backend($Parent) {
    Get-CimInstance Win32_Process -Filter "Name='zhiji-local-api.exe' and ParentProcessId=$($Parent.Id)" | Select-Object -First 1
}

$app = [Diagnostics.Process]::Start((Resolve-Path -LiteralPath $DesktopExe).Path)
try {
    $python = Wait-Until { Find-Backend $app } 25 'Desktop did not start its sidecar'
    $listeners = @(Wait-Until { Get-NetTCPConnection -State Listen -OwningProcess $python.ProcessId -ErrorAction SilentlyContinue } 20 'Sidecar did not listen')
    if ($listeners.Count -ne 1 -or $listeners[0].LocalAddress -ne '127.0.0.1') { throw 'Unexpected sidecar listener' }
    $port = $listeners[0].LocalPort
    $request = Invoke-WebRequest "http://127.0.0.1:$port/health" -MaximumRedirection 0 -NoProxy -SkipHttpErrorCheck -TimeoutSec 4
    if ($request.StatusCode -ne 401) { throw "Unexpected unauthenticated HTTP status $($request.StatusCode)" }
    Write-Output "PASS single loopback listener and unauthenticated 401"
    [void](Wait-Until { Has-Status $app '本地服务已就绪' } 20 'Could not observe the ready status in the Tauri window')
    Write-Output 'PASS the Tauri window shows ready'
    if (-not $app.CloseMainWindow()) { throw 'Closing the desktop window failed' }
    [void](Wait-Until { $app.Refresh(); -not $app.HasExited -and $app.MainWindowHandle -eq 0 } 10 'Closing the window did not hide to tray')
    Write-Output 'PASS closing the window hides to tray while keeping sidecar alive'
    Stop-Process -Id $app.Id -Force
    [void](Wait-Until { $app.HasExited } 10 'Desktop did not exit when stopped')
    [void](Wait-Until { -not (Get-Process -Id $python.ProcessId -ErrorAction SilentlyContinue) } 5 'Sidecar survived the desktop exit')
    [void](Wait-Until { -not (Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue) } 5 'Sidecar listener survived the desktop exit')
    Write-Output 'PASS exiting the desktop releases both sidecar PID and port'
} finally {
    if (-not $app.HasExited) { Stop-Process -Id $app.Id -Force -ErrorAction SilentlyContinue }
}

$app = [Diagnostics.Process]::Start((Resolve-Path -LiteralPath $DesktopExe).Path)
try {
    $python = Wait-Until { Find-Backend $app } 25 'Desktop did not restart its sidecar'
    [void](Wait-Until { Has-Status $app '本地服务已就绪' } 20 'Desktop failed to become ready after restart')
    Stop-Process -Id $python.ProcessId
    [void](Wait-Until { Has-Status $app '本地服务已停止' } 12 'Desktop did not report its child exited')
    Write-Output 'PASS rapid restart and unexpected sidecar exit reflected in the window'
} finally {
    if (-not $app.HasExited) { Stop-Process -Id $app.Id -Force -ErrorAction SilentlyContinue; [void]$app.WaitForExit(10000) }
}
