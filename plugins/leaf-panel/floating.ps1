param([Parameter(Mandatory=$true)][string]$PanelUrl,[Parameter(Mandatory=$true)][string]$DataDir,[string]$ResolverPython="python.exe")
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes,System.Windows.Forms
Add-Type -TypeDefinition ([IO.File]::ReadAllText((Join-Path $PSScriptRoot 'panel-window.cs')))
Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class LeafWindow {
    [DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)] public static extern bool MoveFileEx(string source,string target,uint flags);
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr window, IntPtr after, int x, int y, int w, int h, uint flags);
    [DllImport("user32.dll")] public static extern bool ShowWindowAsync(IntPtr window, int command);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr window);
}
'@
$mutex = New-Object Threading.Mutex($false,"Local\LeafPanelFloating-$(([uri]$PanelUrl).Port)")
$profileDir = Join-Path $DataDir 'floating-edge'
function Find-Panel {
    foreach ($proc in @(Get-Process msedge -ErrorAction SilentlyContinue)) {
        $hwnd=[LeafPanelWindow]::Find($proc.Id)
        if ($hwnd -eq [IntPtr]::Zero) {continue}
        $argv = (Get-CimInstance Win32_Process -Filter "ProcessId=$($proc.Id)").CommandLine
        if ($argv -and $argv.Contains($profileDir)) {return $hwnd}
    }
}
try { $owner = $mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $owner = $true }
if (!$owner) {
    $existing = Find-Panel
    if ($existing) {
        [LeafPanelWindow]::Configure($existing)
        [void][LeafWindow]::ShowWindowAsync($existing,9)
        [void][LeafWindow]::SetForegroundWindow($existing)
    }
    exit
}
$stateFile = Join-Path $DataDir 'visible.json'
$tempFile = Join-Path $DataDir "visible-$PID.tmp"
$resolver = Join-Path $PSScriptRoot 'follow.py'
$OutputEncoding = New-Object Text.UTF8Encoding($false)
$sha = [Security.Cryptography.SHA256]::Create()
$walker = [Windows.Automation.TreeWalker]::ControlViewWalker
$userLabels = @('You said:', '你说：', '你说:', '你说过：') | ForEach-Object {
    New-Object Windows.Automation.PropertyCondition([Windows.Automation.AutomationElement]::NameProperty,$_)
}
$userCondition = New-Object Windows.Automation.OrCondition(,[Windows.Automation.Condition[]]$userLabels)
function Read-VisibleMarks($doc) {
    $labels = $doc.FindAll([Windows.Automation.TreeScope]::Descendants,$userCondition)
    for($i=$labels.Count-1;$i -ge [Math]::Max(0,$labels.Count-3);$i--){
        $node=$labels[$i]
        for($j=0;$j -lt 8;$j++){
            $node=$walker.GetNextSibling($node)
            if(!$node){break}
            $c=$node.Current
            if($c.ControlType -ne [Windows.Automation.ControlType]::Text){continue}
            if($c.Name -match '^(You said|ChatGPT said|你说|ChatGPT 说)[:：]'){break}
            $part=$c.Name -replace '\s',''
            if($part.Length -ge 8){
                [BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($part))).Replace('-','').ToLowerInvariant()
            }
            break
        }
    }
}
function Test-SelectedTitle($doc,$title){
    $named=New-Object Windows.Automation.PropertyCondition([Windows.Automation.AutomationElement]::NameProperty,$title)
    foreach($node in $doc.FindAll([Windows.Automation.TreeScope]::Descendants,$named)){
        $css=$node.Current.ClassName
        if($css -like '*sidebar-item*' -and $css.Contains('[--color-text:var(--color-text-emphasis)]')){return $true}
    }
    return $false
}
$conversationNames=@('Conversation','对话','聊天记录') | ForEach-Object {
    New-Object Windows.Automation.PropertyCondition([Windows.Automation.AutomationElement]::NameProperty,$_)
}
$conversationCondition=New-Object Windows.Automation.OrCondition(,[Windows.Automation.Condition[]]$conversationNames)
$cueTypes=@([Windows.Automation.ControlType]::Text,[Windows.Automation.ControlType]::Button,[Windows.Automation.ControlType]::Hyperlink) | ForEach-Object {
    New-Object Windows.Automation.PropertyCondition([Windows.Automation.AutomationElement]::ControlTypeProperty,$_)
}
$cueCondition=New-Object Windows.Automation.OrCondition(,[Windows.Automation.Condition[]]$cueTypes)
function Read-Viewport($doc){
    $area=$doc.FindFirst([Windows.Automation.TreeScope]::Descendants,$conversationCondition)
    if(!$area){return}
    $bounds=$area.Current.BoundingRectangle
    if($bounds.IsEmpty){return}
    $center=$bounds.Top+$bounds.Height*.44
    $samples=foreach($node in $area.FindAll([Windows.Automation.TreeScope]::Descendants,$cueCondition)){
        $info=$node.Current
        $box=$info.BoundingRectangle
        if($box.IsEmpty -or $box.Height -lt 6 -or $box.Width -lt 12 -or $box.Bottom -lt $bounds.Top -or $box.Top -gt $bounds.Bottom){continue}
        $name=$info.Name
        if(!$name -or $name.Length -gt 8000 -or $name -match '^(Ran |Running |已运行|正在运行)'){continue}
        $value=@{}
        $norm=($name -replace '[^\p{L}\p{Nd}]','').ToLowerInvariant()
        if($norm.Length -ge 16){
            $value.mark=[BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($norm.Substring(0,16)))).Replace('-','').ToLowerInvariant()
        }
        $ref=$name
        if($info.ControlType -eq [Windows.Automation.ControlType]::Hyperlink){
            $pattern=$null
            if($node.TryGetCurrentPattern([Windows.Automation.ValuePattern]::Pattern,[ref]$pattern) -and $pattern.Current.Value -match '^(file:|[A-Za-z]:|/)'){
                $ref=[Uri]::UnescapeDataString($pattern.Current.Value)
            }
        }
        if($ref -match '(?i)([\w.\-/\\]+\.(?:[cm]?[jt]sx?|py|ps1|cs|css|html?|json|tsx|rs|go|cpp|h|gd|tscn|md|ya?ml|toml|java|kt|swift|sql|vue|svelte|sh))(?:(?::|#L)(\d+))?(?=$|[\s，。)）:+#−-])'){
            $value.file=$Matches[1].TrimStart('/','\')
            if($Matches[2]){$value.line=[int]$Matches[2]}
        }
        if($value.Count){[pscustomobject]@{distance=[Math]::Abs(($box.Top+$box.Bottom)/2-$center);data=$value}}
    }
    $samples | Sort-Object distance | Select-Object -First 8 | ForEach-Object {$_.data}
}
try {
    $edge = @("${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe","$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe","$env:LOCALAPPDATA\Microsoft\Edge\Application\msedge.exe") | Where-Object {Test-Path -LiteralPath $_} | Select-Object -First 1
    if (!$edge) {throw '需要 Microsoft Edge 来显示悬浮窗。'}
    $area = [Windows.Forms.Screen]::PrimaryScreen.WorkingArea
    $width = [Math]::Min(510,$area.Width)
    $height = [Math]::Min(710,$area.Height-20)
    $left = $area.Right-$width-12
    $top = $area.Top+12
    $panel = Find-Panel
    if (!$panel) {
        Start-Process -FilePath $edge -ArgumentList @("--user-data-dir=`"$profileDir`"","--app=$PanelUrl","--window-size=$width,$height","--window-position=$left,$top","--no-first-run","--no-default-browser-check")
        for ($i=0;$i -lt 60 -and !$panel;$i++) {
            Start-Sleep -Milliseconds 500
            $panel = Find-Panel
        }
    }
    if (!$panel) {throw '未能识别叶笺的独立窗口。'}
    [LeafPanelWindow]::Configure($panel)
    $documentType = New-Object Windows.Automation.PropertyCondition([Windows.Automation.AutomationElement]::ControlTypeProperty,[Windows.Automation.ControlType]::Document)
    $lastWindow = [IntPtr]::Zero
    $lastJson = ''
    $written = [DateTime]::MinValue
    $lastEvidence = ''; $resolved = ''; $nextResolve = [DateTime]::MinValue
    $confirmedTitle = ''; $confirmedThread = ''; $confirmedWindow = [IntPtr]::Zero
    do {
        $title = ''; $thread = ''; $cues=@(); $marks=@(); $inSidebar=$false
        $readingWindow = $lastWindow
        try {
            $apps = @(Get-Process -Name ChatGPT,Codex -ErrorAction SilentlyContinue | Where-Object {$_.MainWindowHandle -ne 0})
            $front = [LeafWindow]::GetForegroundWindow()
            $app = $apps | Where-Object MainWindowHandle -eq $front | Select-Object -First 1
            if (!$app) {$app = $apps | Where-Object MainWindowHandle -eq $lastWindow | Select-Object -First 1}
            if (!$app -and $apps.Count -eq 1) {$app = $apps[0]}
            if ($app) {
                $readingWindow = $app.MainWindowHandle
                $root = [Windows.Automation.AutomationElement]::FromHandle($readingWindow)
                $doc = $null
                # An image preview and an embedded web preview are also UIA documents.
                # Only a document with a conversation or an explicit chat route owns the reader.
                foreach($candidate in $root.FindAll([Windows.Automation.TreeScope]::Descendants,$documentType)) {
                    $route = $null
                    if ($candidate.TryGetCurrentPattern([Windows.Automation.ValuePattern]::Pattern,[ref]$route) -and
                        $route.Current.Value -match '(?i)/(?:threads?|local|conversation)/([0-9a-f-]{36})(?:[/?#]|$)') {
                        if ($candidate.FindFirst([Windows.Automation.TreeScope]::Descendants,$conversationCondition) -or
                            (Test-SelectedTitle $candidate $candidate.Current.Name)) {
                            $thread=$Matches[1]; $doc=$candidate; break
                        }
                    }
                    if($candidate.FindFirst([Windows.Automation.TreeScope]::Descendants,$conversationCondition)) {
                        $doc=$candidate; break
                    }
                }
                if ($doc) {
                    $lastWindow = $readingWindow
                    $title = $doc.Current.Name
                    if (!$thread -and $title) {
                        $inSidebar=Test-SelectedTitle $doc $title
                        $marks=@(Read-VisibleMarks $doc)
                        $evidence = @{title=$title;inSidebar=$inSidebar;marks=$marks} | ConvertTo-Json -Compress
                        if($evidence -ne $lastEvidence -or [DateTime]::UtcNow -ge $nextResolve){
                            $resolved = ''
                            $answer = $evidence | & $ResolverPython $resolver
                            if($LASTEXITCODE -eq 0 -and $answer -match '^[0-9a-f-]{36}$'){ $resolved = [string]$answer }
                            $lastEvidence = $evidence
                            $nextResolve = [DateTime]::UtcNow.AddSeconds($(if($resolved){30}else{4}))
                        }
                        $thread = $resolved
                    }
                    if($thread){
                        $confirmedWindow=$readingWindow; $confirmedTitle=$title; $confirmedThread=$thread
                        $cues=@(Read-Viewport $doc)
                    } elseif ($title -and $title -ne $confirmedTitle) {
                        $confirmedTitle=''; $confirmedThread=''
                    }
                }
            }
        } catch {}
        if(!$thread -and $confirmedThread -and (!$title -or ($confirmedWindow -eq $readingWindow -and $confirmedTitle -eq $title))){
            $title=$confirmedTitle; $thread=$confirmedThread; $cues=@()
        }
        $json = @{title=$title;thread=$thread;cues=$cues;marks=$marks;inSidebar=$inSidebar} | ConvertTo-Json -Depth 4 -Compress
        if ($json -ne $lastJson -or ([DateTime]::UtcNow-$written).TotalSeconds -gt 4) {
            [IO.File]::WriteAllText($tempFile,$json)
            if ([LeafWindow]::MoveFileEx($tempFile,$stateFile,1)) {$written=[DateTime]::UtcNow;$lastJson=$json}
        }
        Start-Sleep -Milliseconds 650
    } while ([LeafPanelWindow]::IsWindow($panel))
} catch {
    [IO.File]::WriteAllText((Join-Path $DataDir 'floating-error.txt'),$_.Exception.Message)
} finally {
    $sha.Dispose()
    if ([IO.File]::Exists($stateFile)) {[IO.File]::Delete($stateFile)}
    $mutex.ReleaseMutex();$mutex.Dispose()
}
