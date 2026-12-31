# Offline: load only helper definitions. Never inspect actual ports or stop a process.
$ErrorActionPreference = 'Stop'
function Assert($Condition,$Message) { if (-not $Condition) { throw $Message } }
function Row($PidValue,$State) {
    [pscustomobject]@{OwningProcess=$PidValue;CimInstanceProperties=@{State=@{Value=$State}}}
}
# Existing synthetic guards must not observe a real port through the fast path.
function Get-NativeTcpCandidates { param([int]$LocalPort) }
$script:probesOpened=0
$script:probesDisposed=0
function Open-LoopbackOwnerProbe {
    $script:probesOpened++
    $p=[pscustomobject]@{}
    $p|Add-Member -MemberType ScriptMethod -Name Dispose -Value { $script:probesDisposed++ }
    $p
}
function Get-NetTCPConnection { param($LocalPort,$ErrorAction)
    Assert ($LocalPort -eq 8001) 'Unexpected port'
    $script:calls++
    if ($script:legacyError) { throw $script:legacyError }
    if ($script:queue.Count) { $script:queue.Dequeue() }
}
function Start-Sleep { param($Milliseconds) Assert ($Milliseconds -eq 500) 'Unexpected retry delay' }
foreach ($case in @{File='update_dashboard_runtime.ps1';Name='Get-RuntimeListeners'}, @{File='launch_published_dashboard.ps1';Name='Get-DashboardListeners'}) {
    $tokens=$null;$parseErrors=$null
    $ast=[System.Management.Automation.Language.Parser]::ParseFile((Join-Path $PSScriptRoot ('../scripts/'+$case.File)),[ref]$tokens,[ref]$parseErrors)
    Assert (-not $parseErrors) 'Production script does not parse'
    $definition=$ast.Find({param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq $case.Name},$true)
    Assert $definition 'Helper missing'
    . ([scriptblock]::Create($definition.Extent.Text))
    $script:queue=New-Object Collections.Queue
    $script:calls=0
    $script:probesOpened=0; $script:probesDisposed=0
    $script:queue.Enqueue(@((Row 12 6),(Row 0 0)))
    $script:queue.Enqueue(@((Row 42 2),(Row 42 0)))
    $found=@(& ($case.Name) -WaitForFirst)
    Assert ($script:calls -eq 2 -and $found.Count -eq 1 -and $found[0].OwningProcess -eq 42) 'Transient miss must retry and deduplicate'
    Assert ($script:probesOpened -eq 2 -and $script:probesDisposed -eq 2) 'Every ownership retry must hold and dispose a fresh probe'
    $script:calls=0
    $script:queue.Enqueue(@((Row 42 2),(Row 84 2)))
    $script:queue.Enqueue(@((Row 42 2)))
    $found=@(& ($case.Name) -WaitForFirst)
    Assert ($script:calls -eq 1 -and $found.Count -eq 2) 'Ambiguous owners must not be retried away'
    $script:queue.Clear()
    $script:calls=0
    $script:queue.Enqueue(@((Row 84 2)))
    $found=@(& ($case.Name) -WaitForFirst)
    Assert ($script:calls -eq 1 -and $found[0].OwningProcess -eq 84) 'Single candidate must reach ownership checks immediately'
    $script:calls=0
    $beforeProbes=$script:probesOpened
    $found=@(& ($case.Name))
    Assert ($script:calls -eq 1 -and $found.Count -eq 0) 'Normal snapshot changed'
    Assert ($script:probesOpened -eq $beforeProbes) 'Ordinary snapshot must not open a connection'
    $script:calls=0
    $found=@(& ($case.Name) -WaitForFirst)
    Assert ($script:calls -eq 7 -and $found.Count -eq 0) 'Empty observations must stay empty after a bounded retry'
    $script:native=@([pscustomobject]@{OwningProcess=42})
    function Get-NativeTcpCandidates { param([int]$LocalPort) $script:native }
    $script:calls=0
    $found=@(& ($case.Name))
    Assert ($script:calls -eq 0 -and $found.Count -eq 1 -and $found[0].OwningProcess -eq 42) 'Positive native observation should preserve the candidate without an extra CIM query'
    $script:native=@([pscustomobject]@{OwningProcess=42},[pscustomobject]@{OwningProcess=84})
    $found=@(& ($case.Name) -WaitForFirst)
    Assert ($script:calls -eq 0 -and $found.Count -eq 2) 'Native ambiguity must reach ownership guards immediately, never be retried away'
    $script:native=@()
    $script:queue.Enqueue(@((Row 77 0)))
    $found=@(& ($case.Name))
    Assert ($script:calls -eq 1 -and $found[0].OwningProcess -eq 77) 'Native absence must use the authoritative legacy fallback'
    $script:legacyError=[Management.Automation.ErrorRecord]::new([Exception]::new('unavailable'),'CmdletizationQuery_NotFound_LocalPort,Get-NetTCPConnection',[Management.Automation.ErrorCategory]::ObjectNotFound,$null)
    Assert (@(& ($case.Name)).Count -eq 0) 'Only a recognized no-port result can be empty'
    $script:legacyError=[Management.Automation.ErrorRecord]::new([Exception]::new('denied'),'SyntheticEnumerationDenied,Get-NetTCPConnection',[Management.Automation.ErrorCategory]::PermissionDenied,$null)
    $closed=$false
    try { $null=& ($case.Name) -WaitForFirst } catch { $closed=$true }
    Assert ($script:probesOpened -eq $script:probesDisposed) 'Failed enumeration must dispose its probe'
    Assert $closed 'Native absence and any non-not-found CIM error must fail closed'
    $script:legacyError=$null
}
'PASS: both launcher listener retry paths'