# Offline function-level checks. Never execute launcher startup, use port 8001,
# read private configuration, or start/stop a real process.
$ErrorActionPreference = 'Stop'
$tokens = $null
$parseErrors = $null
$source = Join-Path $PSScriptRoot '..\scripts\launch_published_dashboard.ps1'
$ast = [Management.Automation.Language.Parser]::ParseFile($source, [ref]$tokens, [ref]$parseErrors)
if ($parseErrors.Count) { throw 'Published launcher must parse in Windows PowerShell.' }
# Loading only function definitions also finds Test-DashboardReady inside try.
foreach ($definition in $ast.FindAll({ param($node) $node -is [Management.Automation.Language.FunctionDefinitionAst] }, $true)) {
    . ([scriptblock]::Create($definition.Extent.Text))
}
$script:assertions = 0
$readinessSeen = @{}
function Assert($Condition, $Message) {
    if (-not $Condition) { throw $Message }
    $script:assertions += 1
}
function New-Connection([int]$Owner, [int]$RawState) {
    [pscustomobject]@{OwningProcess=$Owner; CimInstanceProperties=@{State=@{Value=$RawState}}}
}
$projectRoot = 'C:\synthetic-ajob'
$runtimeRoot = Join-Path $projectRoot '.local-runtime'
$appRoot = Join-Path $runtimeRoot 'releases\candidate'
$releasePrefix = (Join-Path $runtimeRoot 'releases') + '\'
$pythonPath = Join-Path $projectRoot '.venv\Scripts\python.exe'
$databaseCredentialPath = Join-Path $projectRoot 'config\database_url.cred'
$healthUrl = 'http://127.0.0.1:8001/health'
$dashboardUrl = 'http://127.0.0.1:8001/'
$ReuseRunning = $false
$env:DATABASE_URL = $null
$script:connections = @()
$script:processes = @{}
$script:requests = @()
$script:healthStorage = 'sqlite'
$script:healthName = 'AJob'
$script:stopped = @()
$script:retainListener = $false
$script:swapDuringHealth = $false
$script:failedHttp = ""
$script:listenerError = $null
# Existing synthetic guards must not observe a real port through the fast path.
function Get-NativeTcpCandidates { param([int]$LocalPort) }
function Open-LoopbackOwnerProbe { return $null }
function Get-NetTCPConnection {
    param($LocalPort,$State,$ErrorAction)
    if ($script:listenerError) { throw $script:listenerError }
    $script:connections
}
$script:listenerError = [System.Management.Automation.ErrorRecord]::new(
    [System.Exception]::new('synthetic absent port'),
    'CmdletizationQuery_NotFound_LocalPort,Get-NetTCPConnection',
    [System.Management.Automation.ErrorCategory]::ObjectNotFound, $null)
Assert (@(Get-DashboardListeners).Count -eq 0) 'Native no-listener error must prove an empty listener set'
$script:listenerError = [System.Management.Automation.ErrorRecord]::new(
    [System.Exception]::new('synthetic enumerator denied'),
    'SyntheticEnumerationDenied,Get-NetTCPConnection',
    [System.Management.Automation.ErrorCategory]::PermissionDenied, $null)
$failedClosed = $false
try { $null = Get-DashboardListeners } catch { $failedClosed = $_.Exception.Message -eq 'Dashboard listener enumeration failed.' }
Assert $failedClosed 'Any other enumeration failure must throw, never signal a free port'
$script:listenerError = $null
function Get-CimInstance { param($ClassName,$Filter,$ErrorAction)
    $script:processes[[int]($Filter -replace '^ProcessId=', '')]
}
function Test-Path { param($LiteralPath) return $false }
function Invoke-WebRequest { param($Uri,[switch]$UseBasicParsing,$TimeoutSec)
    $script:requests += $Uri
    if ($Uri -eq $healthUrl) {
        if ($script:swapDuringHealth) { $script:connections = @(New-Connection 789 2) }
        return [pscustomobject]@{StatusCode=200;Content=(@{name=$script:healthName;started_at='2026-01-01T00:00:00Z';job_id=7;storage=$script:healthStorage} | ConvertTo-Json)}
    }
    if ($Uri -eq $script:failedHttp) { throw "synthetic failed HTTP" }
    return [pscustomobject]@{StatusCode=200;Content='synthetic page'}
}
function Stop-Process { param($Id,[switch]$Force,$ErrorAction) $script:stopped += $Id; if (-not $script:retainListener) { $script:connections=@() } }
function Start-Sleep { param($Milliseconds) }
function New-Server([string]$Executable=$pythonPath, [string]$Code=$appRoot, [int]$ProcessId=123) {
    [pscustomobject]@{ProcessId=$ProcessId;ParentProcessId=456;ExecutablePath=$Executable;CreationDate=[datetime]'2026-01-01';CommandLine=('"' + $Executable + '" -m uvicorn src.web.app:app --app-dir "' + $Code + '" --host 127.0.0.1 --port 8001')}
}
foreach ($state in 0,2) {
    $script:connections = @(New-Connection 123 $state)
    $script:processes = @{123=(New-Server)}
    $script:requests = @()
    Assert (@(Get-DashboardListeners).Count -eq 1) "Raw TCP state $state must identify a candidate listener"
    Assert (Test-DashboardReady) "Owned healthy raw-state-$state server must be ready"
    Assert (($script:requests -join ',') -eq "$healthUrl,$dashboardUrl,http://127.0.0.1:8001/jobs/7") 'Readiness must probe health, home and representative detail'
}
$httpsMode = $true
$httpsCredentialPath = Join-Path $projectRoot 'config\local_job_https.cred'
Assert (-not (Test-DashboardReady)) 'HTTPS opt-in must reject SQLite readiness'
$script:healthStorage = 'postgres'
Assert (-not (Test-DashboardReady)) 'HTTPS opt-in must reject direct SQL readiness'
$script:healthStorage = 'https'
Assert (Test-DashboardReady) 'A verified owned HTTPS backend is ready'
$httpsMode = $false
Assert (-not (Test-DashboardReady)) 'Existing default backend must reject HTTPS readiness'
$script:healthStorage = 'sqlite'
$script:connections = @((New-Connection 123 0),(New-Connection 123 2),(New-Connection 0 0),(New-Connection 999 11))
Assert (@(Get-DashboardListeners).Count -eq 1) 'Deduplicate owner and ignore PID 0/TIME_WAIT'
Assert (Test-DashboardReady) 'Extra TIME_WAIT and duplicate rows must not hide the healthy owner'
$script:connections += New-Connection 789 2
Assert (-not (Test-DashboardReady)) 'Different listener owners must fail readiness'
$script:connections = @(New-Connection 123 0)
$script:processes[123] = New-Server 'C:\foreign\python.exe'
Assert (-not (Test-DashboardReady)) 'Foreign interpreter must fail even with AJob health and port 8001'
$refused = $false
try { Stop-OwnedDashboard $script:connections[0] } catch { $refused=$true }
Assert ($refused -and $script:stopped.Count -eq 0) 'Foreign owner must never be stopped'
$script:processes[123] = New-Server $pythonPath 'C:\foreign\application'
Assert ($null -eq (Get-AJobProcess 123)) 'Foreign application directory must not prove ownership'
$script:processes[123] = New-Server $pythonPath (Join-Path $runtimeRoot 'releases\previous')
Assert (-not (Test-DashboardReady)) 'Owned but different runtime must fail selected-runtime readiness'
$ReuseRunning = $true
Assert (Test-DashboardReady) 'Reuse may accept an existing verified owned runtime'
$script:processes[123] = New-Server 'C:\foreign\python.exe'
Assert (-not (Test-DashboardReady)) 'Reuse must still verify interpreter ownership'
$ReuseRunning = $false
$script:processes[123] = New-Server $pythonPath $projectRoot
$refused = $false
try { Stop-OwnedDashboard $script:connections[0] -PublishedOnly } catch { $refused = $true }
Assert ($refused -and $script:stopped.Count -eq 0) 'Updater must never stop a development server'
$script:processes[123] = New-Server $pythonPath (Join-Path $runtimeRoot 'releases\previous')
Assert (Test-PublishedProcess $script:processes[123]) 'Published release is eligible for verified replacement'
$script:processes[123] = New-Server 'C:\base-python\python.exe'
$script:processes[456] = New-Server $pythonPath $appRoot 456
Assert ($null -ne (Get-AJobProcess 123)) 'Windows venv interpreter delegation must prove ownership'
$script:processes[456].CreationDate = [datetime]'2026-01-02'
Assert ($null -eq (Get-AJobProcess 123)) 'A newer recycled parent must not establish ownership'
$script:processes = @{123=(New-Server)}
$script:healthName = 'Other application'
Assert (-not (Test-DashboardReady)) 'Owned process must still serve AJob health'
$script:healthStorage = 'sqlite'
$script:healthName = 'AJob'
Stop-OwnedDashboard $script:connections[0]
Assert (($script:stopped -join ',') -eq '123') 'Only verified current owner may be stopped'

# A SHA-specific interpreter must never get ownership of another release.
$releaseA = 'a' * 40
$releaseB = 'b' * 40
$legacyPython = $pythonPath
$appRoot = Join-Path $runtimeRoot "releases\$releaseA"
$pythonPath = Get-ReleasePython $appRoot
$otherApp = Join-Path $runtimeRoot "releases\$releaseB"
$otherPython = Get-ReleasePython $otherApp
$script:connections = @(New-Connection 123 2)
$script:processes[123] = New-Server $pythonPath $otherApp
Assert ($null -eq (Get-AJobProcess 123)) 'Different release interpreter must not establish ownership'
$script:processes[123] = New-Server $pythonPath $appRoot
Assert (Test-DashboardReady) 'The selected coherent release and interpreter must be ready'
$script:processes[123] = New-Server $otherPython $otherApp
Assert (-not (Test-DashboardReady)) 'Different coherent pair is not the requested ready release'
Stop-OwnedDashboard $script:connections[0] -PublishedOnly
Assert ($script:stopped[-1] -eq 123) 'A previous coherent published pair is eligible for verified replacement'

# Simulate an incumbent that keeps accepting HTTP after Stop-Process returns.
$script:retainListener = $true
$script:connections = @(New-Connection 123 2)
$script:processes[123] = New-Server $otherPython $otherApp
$script:requests = @()
$replacementAdmitted = $false
try { Stop-OwnedDashboard $script:connections[0] -PublishedOnly -ReleaseTimeoutMs 0; $replacementAdmitted = $true } catch { }
Assert (-not $replacementAdmitted) 'Incumbent retained on port must block any replacement startup'
Assert ($readinessSeen.ContainsKey('after-stop port-release-timeout owners=123')) 'Retained incumbent PID must be diagnostic'
$launch = [pscustomobject]@{Id=456;StartTime=[datetime]'2026-01-01';HasExited=$false}
Assert (-not (Test-DashboardReady -Launch $launch)) 'Healthy incumbent of another release fails before HTTP'
Assert ($script:requests.Count -eq 0) 'Do not probe a different release'
$script:retainListener = $false
Stop-OwnedDashboard $script:connections[0] -PublishedOnly -ReleaseTimeoutMs 0
Assert ($readinessSeen.ContainsKey('after-stop port-free owners=')) 'Vacated port produces explicit proof'
$script:connections = @(New-Connection 123 2)
$script:processes[123] = New-Server 'C:\base-python\python.exe'
$script:processes[456] = New-Server $pythonPath $appRoot 456
Assert (Test-DashboardReady -Launch $launch) 'Selected release child and same owner through all HTTP checks must pass'
$script:failedHttp = $dashboardUrl
Assert (-not (Test-DashboardReady -Launch $launch)) 'Home HTTP failure must reject a healthy selected release'
Assert ($readinessSeen.ContainsKey('verify-selected home-http owners=123')) 'Home HTTP failure has a fixed category'
$script:failedHttp = 'http://127.0.0.1:8001/jobs/7'
Assert (-not (Test-DashboardReady -Launch $launch)) 'Detail HTTP failure must reject a healthy selected release'
Assert ($readinessSeen.ContainsKey('verify-selected detail-http owners=123')) 'Detail HTTP failure has a fixed category'
$script:failedHttp = ""
$otherLaunch = [pscustomobject]@{Id=777;StartTime=[datetime]'2026-01-01';HasExited=$false}
Assert (-not (Test-DashboardReady -Launch $otherLaunch)) 'A healthy selected release that belongs to another launch must fail'
$script:swapDuringHealth = $true
$script:processes[789] = New-Server $pythonPath $appRoot 789
Assert (-not (Test-DashboardReady -Launch $launch)) 'Changing owner during HTTP requests must fail the final ownership proof'
Assert ($readinessSeen.ContainsKey('verify-selected listener-changed owners=789')) 'The changed listener PID must be diagnostic'
$script:swapDuringHealth = $false

# Sequence only the final socket observation; no real processes or sockets.
$script:ownerSamples = @()
$script:ownerSampleCount = 0
function Get-NetTCPConnection {
    param($LocalPort,$State,$ErrorAction)
    $script:ownerSampleCount++
    if ($script:ownerSamples.Count -gt 0) {
        $next = $script:ownerSamples[0]
        $script:ownerSamples = @($script:ownerSamples | Select-Object -Skip 1)
        if ($next) { New-Connection $next 2 }
        return
    }
    $script:connections
}
$previous = New-Connection 123 2
$script:processes[123] = New-Server $otherPython $otherApp
$script:connections = @($previous)
$script:ownerSamples = @(0, 123)
$before = $script:stopped.Count
Stop-OwnedDashboard $previous -PublishedOnly
Assert ($script:stopped.Count -eq $before + 1 -and $script:stopped[-1] -eq 123) 'An empty observation followed by the same published owner may stop only that PID'

$before = $script:stopped.Count
foreach ($samples in @(@{owners=@(789,123); expected=1}, @{owners=@(0,0,0,0,0,0,0); expected=7})) {
    $script:connections = @()
    $script:ownerSamples = $samples.owners
    $script:ownerSampleCount = 0
    $refused = $false
    try { Stop-OwnedDashboard $previous -PublishedOnly } catch { $refused = $true }
    Assert ($refused -and $script:stopped.Count -eq $before) 'Changed or persistently missing ownership must never stop a process'
    Assert ($script:ownerSampleCount -eq $samples.expected) 'Only empty observations may be retried, up to the existing bounded limit'
}

# Execute the complete startup path in a child shell with synthetic filesystem
# and process fixtures. Every network/process operation is replaced; no server,
# credentials or production port is used. A dead child must fail before sleeping.
$fixture = Join-Path ([IO.Path]::GetTempPath()) ('ajob-startup-' + [guid]::NewGuid().ToString('N'))
$fixtureCode = Join-Path $fixture '.local-runtime\code\src\web'
[void][IO.Directory]::CreateDirectory($fixtureCode)
[void][IO.Directory]::CreateDirectory((Join-Path $fixture '.venv\Scripts'))
[void][IO.Directory]::CreateDirectory((Join-Path $fixture 'config'))
[IO.File]::WriteAllText((Join-Path $fixtureCode 'app.py'), '# synthetic, never imported')
[IO.File]::WriteAllText((Join-Path $fixture '.venv\Scripts\python.exe'), 'never executed')
# Synthetic DPAPI fixture: exact key set, owner-only decryption, no launch.
$httpsCredentialPath = Join-Path $fixture 'fake_https.cred'
$httpsEnvNames = @("AJOB_SUPABASE_URL","AJOB_SUPABASE_PUBLISHABLE_KEY","AJOB_SUPABASE_AUTH_EMAIL",
                   "AJOB_SUPABASE_AUTH_PASSWORD","AJOB_SUPABASE_AUTH_SUBJECT")
$fixtureConfig = @{}
foreach ($name in $httpsEnvNames) { $fixtureConfig[$name] = 'synthetic' }
$fixtureSecure = ConvertTo-SecureString -String ($fixtureConfig | ConvertTo-Json -Compress) -AsPlainText -Force
[IO.File]::WriteAllText($httpsCredentialPath,(ConvertFrom-SecureString -SecureString $fixtureSecure),[Text.Encoding]::ASCII)
$fixtureSecure.Dispose()
$decoded = Read-LocalHttpsCredential
Assert ($decoded.Count -eq 5 -and $decoded.AJOB_SUPABASE_AUTH_SUBJECT -eq 'synthetic') 'Protected HTTPS config decodes exact keys'
[IO.File]::WriteAllText($httpsCredentialPath,'not an encrypted credential',[Text.Encoding]::ASCII)
$denied = $false
try { $null = Read-LocalHttpsCredential } catch { $denied = $true }
Assert $denied 'Invalid protected credential must fail closed'
$fixtureLauncher = Join-Path $fixture 'launcher.ps1'
$launcherText = [IO.File]::ReadAllText($source).Replace('Local\AJobDashboardLauncher', ('Local\AJobStartupTest' + [guid]::NewGuid().ToString('N')))
[IO.File]::WriteAllText($fixtureLauncher, $launcherText)
$wrapper = @'
param($Launcher,$Root)
$ErrorActionPreference='Stop'
$env:DATABASE_URL=$null
$env:RESUME_DIRECTORY=$null
function Add-Type { param($TypeDefinition,$ErrorAction) throw "Synthetic native provider unavailable" }
function Get-NetTCPConnection { param($LocalPort,$State,$ErrorAction) }
function Get-CimInstance { param($ClassName,$Filter,$ErrorAction) }
function Start-Process { param($FilePath,$WindowStyle,$ArgumentList,$WorkingDirectory,$RedirectStandardOutput,$RedirectStandardError,[switch]$PassThru)
    [pscustomobject]@{Id=9001;HasExited=$true;StartTime=[datetime]::Now}
}
function Stop-Process { throw 'No process should be stopped in the dead-child fixture' }
function Start-Sleep { throw 'An exited startup must fail before polling/sleeping' }
& $Launcher -DataRoot $Root -NoBrowser -NonInteractive
exit $LASTEXITCODE
'@
$wrapperPath = Join-Path $fixture 'run.ps1'
[IO.File]::WriteAllText($wrapperPath, $wrapper)
$result = & "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File $wrapperPath -Launcher $fixtureLauncher -Root $fixture 2>&1
Assert ($LASTEXITCODE -eq 1) 'Exited startup must return failure'
Assert (($result -join "`n") -like '*did not become ready*') 'Dead child must reach controlled startup failure without waiting or stopping unrelated processes'

# Test only the flag-propagation branches from both launchers. No User registry
# values are read or written and no application is launched.
$flagBefore = [Environment]::GetEnvironmentVariable('AJOB_STAGE_A_DECISIONS', 'Process')
try {
    foreach ($launcherName in @('launch_published_dashboard.ps1', 'start_private_mobile.ps1')) {
        $flagAst = [Management.Automation.Language.Parser]::ParseFile(
            (Join-Path $PSScriptRoot ('..\scripts\' + $launcherName)), [ref]$tokens, [ref]$parseErrors)
        Assert ($parseErrors.Count -eq 0) 'Stage A launcher must parse'
        $branch = @($flagAst.FindAll({param($node)
            $node -is [Management.Automation.Language.IfStatementAst] -and
            $node.Clauses[0].Item1.Extent.Text -eq '$null -ne $stageAPreference'
        }, $true))
        Assert ($branch.Count -eq 1) 'Each launcher must explicitly propagate the owner preference'
        foreach ($case in @(
            @{Preference=$null;Inherited=$null;Expected=$null},
            @{Preference=$null;Inherited='1';Expected='1'},
            @{Preference='1';Inherited='0';Expected='1'},
            @{Preference='0';Inherited='1';Expected='0'},
            @{Preference='invalid';Inherited='1';Expected='0'}
        )) {
            [Environment]::SetEnvironmentVariable('AJOB_STAGE_A_DECISIONS', $case.Inherited, 'Process')
            $stageAPreference = $case.Preference
            . ([scriptblock]::Create($branch[0].Extent.Text))
            Assert ([Environment]::GetEnvironmentVariable('AJOB_STAGE_A_DECISIONS','Process') -ceq $case.Expected) 'Stage A opt-in precedence/rollback mismatch'
        }
    }
}
finally {
    [Environment]::SetEnvironmentVariable('AJOB_STAGE_A_DECISIONS', $flagBefore, 'Process')
}
Write-Output "PASS: $script:assertions assertions; raw TCP states, listener deduplication, ownership, reuse, readiness and safe termination."
# The expected failed child leaves LASTEXITCODE=1. Report this test script's
# successful assertions explicitly to callers such as the Actions shell wrapper.
& (Join-Path $PSScriptRoot 'test_runtime_listener_retry.ps1')
exit 0
