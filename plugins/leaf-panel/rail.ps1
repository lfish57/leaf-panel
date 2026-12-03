param([Parameter(Mandatory=$true)][string]$Python,[Parameter(Mandatory=$true)][string]$PanelScript,[Parameter(Mandatory=$true)][string]$PanelUrl,[Parameter(Mandatory=$true)][string]$DataDir)
$ErrorActionPreference='Stop'
$mutex=New-Object Threading.Mutex($false,"Local\LeafPanelRail-$(([uri]$PanelUrl).Port)")
try { $owner=$mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $owner=$true }
if (!$owner) { $mutex.Dispose(); return }
try {
    Add-Type -AssemblyName System.Windows.Forms,System.Drawing,UIAutomationClient,UIAutomationTypes,WindowsBase,System.Management
    $references=@([Windows.Forms.Form],[Drawing.Graphics],[Windows.Automation.AutomationElement],[Windows.Automation.ControlType],[Windows.Rect],[Management.ManagementObjectSearcher]) | ForEach-Object { $_.Assembly.Location }
    $source=[IO.File]::ReadAllText((Join-Path $PSScriptRoot 'rail.cs')) + [Environment]::NewLine + [IO.File]::ReadAllText((Join-Path $PSScriptRoot 'panel-window.cs'))
    Add-Type -TypeDefinition $source -ReferencedAssemblies $references
    [LeafRail]::Run($Python,$PanelScript,$PanelUrl,$DataDir)
} catch {
    [IO.Directory]::CreateDirectory($DataDir) | Out-Null
    [IO.File]::WriteAllText((Join-Path $DataDir 'rail-error.txt'),$_.Exception.ToString())
    throw
} finally { $mutex.ReleaseMutex(); $mutex.Dispose() }
