param(
    [string]$ResumeDirectory = "",
    [switch]$NoBrowser,
    [switch]$NonInteractive,
    [string]$RuntimeCodeRoot = "",
    [string]$RuntimePython = "",
    [string]$DataRoot = "",
    [switch]$ReuseRunning,
    [switch]$ReplacePublishedOnly
)

$ErrorActionPreference = "Stop"
Import-Module (Join-Path $PSHOME "Modules\Microsoft.PowerShell.Security\Microsoft.PowerShell.Security.psd1")
$projectRoot = if ($DataRoot) { (Resolve-Path -LiteralPath $DataRoot).Path } else { (Resolve-Path (Join-Path $PSScriptRoot "..")).Path }
$runtimeRoot = Join-Path $projectRoot ".local-runtime"
$appRoot = if ($RuntimeCodeRoot) { [IO.Path]::GetFullPath($RuntimeCodeRoot) } else { Join-Path $runtimeRoot "code" }
$releasePrefix = (Join-Path $runtimeRoot "releases") + "\"
if ($appRoot -ine (Join-Path $runtimeRoot "code") -and -not $appRoot.StartsWith($releasePrefix, [StringComparison]::OrdinalIgnoreCase)) { throw "Untrusted runtime path." }
if (-not (Test-Path -LiteralPath (Join-Path $appRoot "src\web\app.py"))) { throw "The published AJob runtime is missing." }
$localSettingsPath = Join-Path $projectRoot "config\local_settings.txt"
if (-not $ResumeDirectory -and (Test-Path -LiteralPath $localSettingsPath)) {
    $ResumeDirectory = (Get-Content -LiteralPath $localSettingsPath -Raw -Encoding UTF8).Trim()
}
$legacyPython = Join-Path $projectRoot ".venv\Scripts\python.exe"
$pythonPath = $legacyPython
$databaseCredentialPath = Join-Path $projectRoot "config\database_url.cred"
$httpsCredentialPath = Join-Path $projectRoot "config\local_job_https.cred"
$httpsMode = Test-Path -LiteralPath $httpsCredentialPath
$httpsEnvNames = @("AJOB_SUPABASE_URL","AJOB_SUPABASE_PUBLISHABLE_KEY","AJOB_SUPABASE_AUTH_EMAIL",
                   "AJOB_SUPABASE_AUTH_PASSWORD","AJOB_SUPABASE_AUTH_SUBJECT")
$dashboardUrl = "http://127.0.0.1:8001/"
$healthUrl = "http://127.0.0.1:8001/health"
$serverPidPath = Join-Path $projectRoot "config\local_server.pid"
$launcherMutex = New-Object System.Threading.Mutex($false, "Local\AJobDashboardLauncher")
$lockAcquired = $false

function Show-LauncherError([string]$Message) {
    if ($NonInteractive) {
        Write-Output $Message
    }
    else {
        Add-Type -AssemblyName PresentationFramework
        [System.Windows.MessageBox]::Show($Message, "AJob") | Out-Null
    }
}

$readinessSeen = @{}
# Fixed categories and numeric owner IDs only. Never log exceptions, request
# contents, paths, environment variables, or process arguments.
function Write-DashboardDiagnostic([string]$Phase, [string]$Result, $Listeners = @()) {
    $ids = @($Listeners | ForEach-Object { [int]$_.OwningProcess } | Sort-Object -Unique)
    $line = "$Phase $Result owners=$($ids -join ',')"
    if ($readinessSeen.Count -ge 80 -or $readinessSeen.ContainsKey($line)) { return }
    $readinessSeen[$line] = $true
    try {
        $folder = Join-Path $projectRoot 'data'
        if (Test-Path -LiteralPath $folder -PathType Container) {
            Add-Content -LiteralPath (Join-Path $folder 'dashboard-readiness.log') -Encoding ASCII -Value ("{0:o} {1}" -f [DateTime]::UtcNow, $line) -ErrorAction Stop
        }
    } catch { }
}

function Get-NativeTcpCandidates([int]$LocalPort) {
    # The native snapshot is an optional, positive-evidence fast path only.
    # No candidate, malformed table, or unavailable API falls back to the
    # existing CIM provider. Every call takes a fresh IPv4 AND IPv6 snapshot.
    try {
        if (-not ('AJobNativeTcpOwnerTableV1' -as [type])) {
            Add-Type -ErrorAction Stop -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;

public static class AJobNativeTcpOwnerTableV1 {
    // Windows IP Helper GetExtendedTcpTable, TCP_TABLE_OWNER_PID_ALL.
    // The MIB_TCPROW_OWNER_PID and MIB_TCP6ROW_OWNER_PID fields are
    // DWORD-aligned. The table begins with a DWORD row count.
    [DllImport("iphlpapi.dll", ExactSpelling=true)]
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    private static extern uint GetExtendedTcpTable(
        IntPtr table, ref uint size, [MarshalAs(UnmanagedType.Bool)] bool sort,
        uint family, int tableClass, uint reserved);

    private static void ReadFamily(uint family, int port, int rowSize,
            int portOffset, int stateOffset, int pidOffset, HashSet<int> owners) {
        const uint BufferTooSmall = 122;
        const uint MaxBytes = 16 * 1024 * 1024;
        for (int attempt = 0; attempt < 5; ++attempt) {
            uint size = 0;
            uint result = GetExtendedTcpTable(IntPtr.Zero, ref size, false, family, 5, 0);
            if (result != BufferTooSmall || size < 4 || size > MaxBytes)
                throw new InvalidOperationException("TCP table sizing failed.");
            uint capacity = size;
            IntPtr data = Marshal.AllocHGlobal((int)capacity);
            try {
                result = GetExtendedTcpTable(data, ref size, false, family, 5, 0);
                if (result == BufferTooSmall) continue;
                if (result != 0 || size < 4 || size > capacity)
                    throw new InvalidOperationException("TCP table query failed.");
                ReadCandidates(data, size, port, rowSize, portOffset, stateOffset, pidOffset, owners);
                return;
            } finally { Marshal.FreeHGlobal(data); }
        }
        throw new InvalidOperationException("TCP table changed during enumeration.");
    }

    private static void ReadCandidates(IntPtr data, uint size, int port, int rowSize,
            int portOffset, int stateOffset, int pidOffset, HashSet<int> owners) {
        int count = Marshal.ReadInt32(data);
        if (count < 0 || 4L + (long)count * rowSize > size)
            throw new InvalidOperationException("Invalid TCP table.");
        for (int index = 0; index < count; ++index) {
            int offset = 4 + index * rowSize;
            uint rawPort = unchecked((uint)Marshal.ReadInt32(data, offset + portOffset));
            // The low 16 bits hold the port in network byte order.
            int localPort = (int)(((rawPort & 255) << 8) | ((rawPort >> 8) & 255));
            if (localPort != port) continue;
            int state = Marshal.ReadInt32(data, offset + stateOffset);
            int pid = Marshal.ReadInt32(data, offset + pidOffset);
            // State 0 is not documented as LISTEN; Windows can return
            // it for a real owner. Preserve the original CIM predicate
            // (positive PID, raw state 0 or 2), never infer ownership.
            if (state < 0 || state > 12 || pid < 0)
                throw new InvalidOperationException("Invalid TCP candidate mapping.");
            if (pid > 0 && (state == 0 || state == 2)) owners.Add(pid);
        }
    }

    public static int[] Candidates(int port) {
        if (!BitConverter.IsLittleEndian || port < 1 || port > 65535)
            throw new InvalidOperationException("Unsupported TCP table mapping.");
        var owners = new HashSet<int>();
        // AF_INET: six DWORDs. AF_INET6: two 16-byte addresses and six DWORDs.
        // Include every address/binding; wildcard and IPv6 are not ignored.
        ReadFamily(2, port, 24, 8, 0, 20, owners);
        ReadFamily(23, port, 56, 20, 48, 52, owners);
        var result = new int[owners.Count];
        owners.CopyTo(result);
        return result;
    }
}
'@
        }
        foreach ($ownerId in [AJobNativeTcpOwnerTableV1]::Candidates($LocalPort)) {
            [pscustomobject]@{OwningProcess=$ownerId}
        }
    } catch {
        # A failed/unsupported native observation is not evidence of a free port.
        # Do not log table data or exceptions; the caller uses CIM instead.
        return
    }
}

function Open-LoopbackOwnerProbe {
    # Hold a fresh, bounded loopback connection only during an ownership snapshot.
    # A successful connection does not identify its owner; an unavailable probe
    # does not prove the port is free. All PID/creation checks remain mandatory.
    $probe = [Net.Sockets.TcpClient]::new()
    try {
        $pending = $probe.ConnectAsync('127.0.0.1', 8001)
        if ($pending.Wait(350) -and $probe.Connected) { return $probe }
    } catch { }
    $probe.Dispose()
    return $null
}

function Get-DashboardListeners([switch]$WaitForFirst) {
    $clock = [Diagnostics.Stopwatch]::StartNew()
    for ($attempt = 0; $attempt -lt 7; $attempt++) {
        $probe = if ($WaitForFirst) { Open-LoopbackOwnerProbe } else { $null }
        try {
            $listeners = @(Get-NativeTcpCandidates -LocalPort 8001)
            if ($listeners.Count) { return $listeners }
            # A native empty or failed result is not proof of a free port.
            # Raw state 0 can identify a candidate on Windows. The caller still
            # verifies the actual process and HTTP readiness before using it.
            try {
                $listeners = @(Get-NetTCPConnection -LocalPort 8001 -ErrorAction Stop |
                Where-Object { $_.OwningProcess -gt 0 -and $_.CimInstanceProperties['State'].Value -in @(0, 2) } |
                Group-Object OwningProcess | ForEach-Object { $_.Group[0] })
            } catch {
                if ($_.FullyQualifiedErrorId -notlike 'CmdletizationQuery_NotFound_LocalPort,*') {
                    Write-DashboardDiagnostic 'listener' 'enumeration-failed'
                    throw 'Dashboard listener enumeration failed.'
                }
                $listeners = @()
            }
        } finally {
            if ($probe) { $probe.Dispose() }
        }
        # Retry only an empty observation. Multiple or foreign candidates must
        # reach ownership checks immediately, not be retried away.
        if ($listeners.Count -or -not $WaitForFirst -or $attempt -eq 6 -or $clock.ElapsedMilliseconds -ge 4500) {
            return $listeners
        }
        Start-Sleep -Milliseconds 500
    }
}

function Get-PublishedCode([string]$Path) {
    if ($Path -ieq (Join-Path $runtimeRoot 'code')) { return $true }
    if (-not $Path.StartsWith($releasePrefix, [StringComparison]::OrdinalIgnoreCase)) { return $false }
    # Older published pointers may use the shared legacy venv. Accept a direct
    # child only; a subtree or sibling is not a published release.
    return ($Path.Substring($releasePrefix.Length) -match '^[a-zA-Z0-9_-]+$')
}

function Get-ReleasePython([string]$Path) {
    if ($Path.StartsWith($releasePrefix, [StringComparison]::OrdinalIgnoreCase)) {
        $releaseSha = $Path.Substring($releasePrefix.Length)
        if ($releaseSha -cmatch '^[a-f0-9]{40}$') {
            return (Join-Path $runtimeRoot "environments\$releaseSha\Scripts\python.exe")
        }
    }
}

function Test-ProcessInterpreter($Process, [string[]]$Allowed, [string]$CommandSignature) {
    if ($Process.ExecutablePath -iin $Allowed) { return $true }
    # Windows venv redirectors spawn a base-interpreter child; the matching
    # app/host/port arguments on the parent's command line also bind the pair.
    $parent = Get-CimInstance Win32_Process -Filter "ProcessId=$($Process.ParentProcessId)" -ErrorAction SilentlyContinue
    return ($parent -and $parent.ExecutablePath -iin $Allowed -and
        $parent.CommandLine -match $CommandSignature -and
        ($parent.CommandLine -replace '^\s*(?:"[^"]+"|\S+)\s*', '') -ieq
        ($Process.CommandLine -replace '^\s*(?:"[^"]+"|\S+)\s*', '') -and
        $parent.CreationDate -le $Process.CreationDate)
}

function Get-AJobProcess([int]$ProcessId, [switch]$SelectedOnly) {
    $process = Get-CimInstance Win32_Process -Filter "ProcessId=$ProcessId" -ErrorAction SilentlyContinue
    if (-not $process) { return $null }
    $signature = '(?i)(?:^|\s)-m\s+uvicorn\s+src\.web\.app:app(?:\s|$)'
    if ($process.CommandLine -notmatch $signature -or
        $process.CommandLine -notmatch '(?:^|\s)--host\s+127\.0\.0\.1(?:\s|$)' -or
        $process.CommandLine -notmatch '(?:^|\s)--port\s+8001(?:\s|$)') { return $null }
    if ($process.CommandLine -match '(?:^|\s)--app-dir\s+(?:"([^"]+)"|(\S+))') {
        $appDirectory = if ($Matches[1]) { $Matches[1] } else { $Matches[2] }
        $appDirectory = [IO.Path]::GetFullPath($appDirectory).TrimEnd('\')
        if ($appDirectory -ine $projectRoot.TrimEnd('\') -and -not (Get-PublishedCode $appDirectory)) { return $null }
        if ($SelectedOnly -and $appDirectory -ine $appRoot) { return $null }
        $historicalPython = if ($legacyPython) { $legacyPython } else { $pythonPath }
        $allowed = @($historicalPython)
        $releasePython = Get-ReleasePython $appDirectory
        if ($releasePython) { $allowed += $releasePython }
        if ($SelectedOnly) { $allowed = @($pythonPath) }
        if (Test-ProcessInterpreter $process $allowed $signature) { return $process }
        return $null
    }
    if ($SelectedOnly) { return $null }
    # Recognize the exact project-root command used by the previous launcher.
    $legacyOwnerPython = if ($legacyPython) { $legacyPython } else { $pythonPath }
    if (-not (Test-ProcessInterpreter $process @($legacyOwnerPython) $signature)) { return $null }
    $launcherProcessId = $process.ParentProcessId
    if ($process.ExecutablePath -ine $legacyOwnerPython) {
        $parent = Get-CimInstance Win32_Process -Filter "ProcessId=$launcherProcessId" -ErrorAction SilentlyContinue
        if (-not $parent) { return $null }
        $launcherProcessId = $parent.ParentProcessId
    }
    $legacyLauncher = Get-CimInstance Win32_Process -Filter "ProcessId=$launcherProcessId" -ErrorAction SilentlyContinue
    $rootCommand = "Set-Location -LiteralPath '" + $projectRoot.Replace("'", "''") + "'"
    if ($legacyLauncher -and $legacyLauncher.CommandLine.Contains($rootCommand) -and
        $legacyLauncher.CommandLine.Contains($legacyOwnerPython)) { return $process }
    return $null
}

function Test-PublishedProcess($Process) {
    if (-not $Process -or $Process.CommandLine -notmatch '(?:^|\s)--app-dir\s+(?:"([^"]+)"|(\S+))') { return $false }
    $path = if ($Matches[1]) { $Matches[1] } else { $Matches[2] }
    return (Get-PublishedCode ([IO.Path]::GetFullPath($path).TrimEnd('\')))
}

function Stop-OwnedDashboard($Listener, [switch]$PublishedOnly, [int]$ReleaseTimeoutMs = 5000) {
    $owned = Get-AJobProcess ([int]$Listener.OwningProcess)
    if (-not $owned) { throw 'The port owner could not be verified as this AJob installation.' }
    # Recheck creation time and port ownership immediately before termination;
    # persisted PIDs can be stale or recycled after a Windows restart.
    # Retry only an empty socket observation; any nonempty ambiguity is final.
    $stillListening = @(Get-DashboardListeners -WaitForFirst)
    $current = Get-AJobProcess ([int]$owned.ProcessId)
    if ($stillListening.Count -ne 1 -or $stillListening[0].OwningProcess -ne $owned.ProcessId -or
        -not $current -or $current.CreationDate -ne $owned.CreationDate -or
        ($PublishedOnly -and -not (Test-PublishedProcess $current))) {
        Write-DashboardDiagnostic 'before-stop' 'owner-unverified' $stillListening
        throw 'The port owner changed during launch; no process was stopped.'
    }
    Write-DashboardDiagnostic 'before-stop' 'verified-owner' $stillListening
    Stop-Process -Id $owned.ProcessId -Force -ErrorAction Stop
    $deadline = [Diagnostics.Stopwatch]::StartNew()
    do {
        $remaining = @(Get-DashboardListeners)
        if ($remaining.Count -eq 0) {
            Write-DashboardDiagnostic 'after-stop' 'port-free'
            return
        }
        Write-DashboardDiagnostic 'after-stop' 'port-occupied' $remaining
        if ($deadline.ElapsedMilliseconds -ge $ReleaseTimeoutMs) { break }
        Start-Sleep -Milliseconds 200
    } while ($true)
    Write-DashboardDiagnostic 'after-stop' 'port-release-timeout' $remaining
    throw 'Dashboard port did not become free; no replacement was started.'
}

if ($RuntimePython) {
    $releasePython = Get-ReleasePython $appRoot
    if ($RuntimePython -ine $legacyPython -and (-not $releasePython -or $RuntimePython -ine $releasePython)) {
        throw 'Untrusted runtime interpreter.'
    }
    $pythonPath = $RuntimePython
}

try {
    # A desktop double-click can start two launcher processes. Do not queue the
    # second process: waiting would make it open a second browser tab after the
    # first launcher releases the mutex.
    try { $lockAcquired = $launcherMutex.WaitOne([TimeSpan]::Zero) }
    catch [System.Threading.AbandonedMutexException] { $lockAcquired = $true }
    if (-not $lockAcquired) {
        exit 0
    }

    if (-not (Test-Path -LiteralPath $pythonPath)) {
        Show-LauncherError "The AJob Python environment was not found. Run the local setup first."
        exit 1
    }

function Read-LocalHttpsCredential {
    # DPAPI current-user encrypted JSON, never emitted or passed in arguments.
    $file = Get-Item -LiteralPath $httpsCredentialPath
    if ($file.PSIsContainer -or ($file.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $file.Length -gt 65536) {
        throw "Invalid HTTPS credential file."
    }
    $secure = ConvertTo-SecureString -String (Get-Content -LiteralPath $httpsCredentialPath -Raw -Encoding ASCII).Trim()
    $pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try {
        $values = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer) | ConvertFrom-Json
        $names = @($values.PSObject.Properties.Name)
        if ($names.Count -ne $httpsEnvNames.Count -or @($names | Where-Object { $_ -cnotin $httpsEnvNames }).Count) {
            throw "Invalid HTTPS credential schema."
        }
        $result = @{}
        foreach ($name in $httpsEnvNames) {
            if ($values.$name -isnot [string] -or [string]::IsNullOrWhiteSpace($values.$name)) {
                throw "Missing HTTPS credential value."
            }
            $result[$name] = $values.$name
        }
        return $result
    }
    finally {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer)
        $secure.Dispose()
    }
}

function Test-DashboardReady($Launch = $null) {
    $phase = if ($Launch) { 'verify-selected' } else { 'verify-existing' }
    $step = 'listener-count'
    $listeners = @()
    try {
        $listeners = @(Get-DashboardListeners)
        if ($listeners.Count -ne 1 -or -not (Get-AJobProcess ([int]$listeners[0].OwningProcess))) {
            Write-DashboardDiagnostic $phase $step $listeners; return $false
        }
        if ($Launch) { Write-DashboardDiagnostic 'after-start' 'observed-owner' $listeners }
        $step = 'selected-owner'
        # A healthy development server is still the wrong published runtime.
        $owner = Get-AJobProcess ([int]$listeners[0].OwningProcess) -SelectedOnly:(-not $ReuseRunning -or $null -ne $Launch)
        if (-not $owner) { Write-DashboardDiagnostic $phase $step $listeners; return $false }
        $step = 'selected-launch-pid'
        if ($Launch -and (($owner.ProcessId -ne $Launch.Id -and $owner.ParentProcessId -ne $Launch.Id) -or
            $owner.CreationDate -lt $Launch.StartTime.AddSeconds(-1) -or $Launch.HasExited)) {
            Write-DashboardDiagnostic $phase $step $listeners; return $false
        }
        $step = 'app-directory'
        if ($owner.CommandLine -notmatch '(?:^|\s)--app-dir\s+(?:"([^"]+)"|(\S+))') { Write-DashboardDiagnostic $phase $step $listeners; return $false }
        $runningRoot = if ($Matches[1]) { $Matches[1] } else { $Matches[2] }
        if (-not $ReuseRunning -and [IO.Path]::GetFullPath($runningRoot).TrimEnd('\') -ine $appRoot.TrimEnd('\')) { Write-DashboardDiagnostic $phase $step $listeners; return $false }
        $step = "health-http"
        $healthResponse = Invoke-WebRequest -Uri $healthUrl -UseBasicParsing -TimeoutSec 6
        $step = "health-identity"
        $health = $healthResponse.Content | ConvertFrom-Json
        if ($healthResponse.StatusCode -ne 200 -or $health.name -ne "AJob") {
            Write-DashboardDiagnostic $phase $step $listeners; return $false
        }
        if ([string]::IsNullOrWhiteSpace([string]$health.started_at)) {
            Write-DashboardDiagnostic $phase $step $listeners; return $false
        }
        $step = "source-freshness"
        $serverStartedAt = [DateTimeOffset]::Parse([string]$health.started_at).UtcDateTime
        $dashboardSources = @(
            (Join-Path $appRoot "src\web\app.py"),
            (Join-Path $appRoot "src\web\templates\dashboard.html"),
            (Join-Path $appRoot "src\web\static\app.css"),
            (Join-Path $appRoot "src\web\static\ui.js"),
            (Join-Path $appRoot "config\companies.yaml"),
            (Join-Path $appRoot "src\web\security.py")
        )
        if ($httpsMode) { $dashboardSources += $httpsCredentialPath }
        elseif (Test-Path -LiteralPath $databaseCredentialPath) { $dashboardSources += $databaseCredentialPath }
        foreach ($sourcePath in $dashboardSources) {
            if (-not $ReuseRunning -and (Test-Path -LiteralPath $sourcePath) -and (Get-Item -LiteralPath $sourcePath).LastWriteTimeUtc -gt $serverStartedAt) {
                Write-DashboardDiagnostic $phase $step $listeners; return $false
            }
        }
        $step = "storage-backend"
        if (($httpsMode -and $health.storage -ne "https") -or
            (-not $httpsMode -and ($health.storage -eq "https" -or
             (($env:DATABASE_URL -or (Test-Path -LiteralPath $databaseCredentialPath)) -and $health.storage -ne "postgres")))) {
            Write-DashboardDiagnostic $phase $step $listeners; return $false
        }
        $step = "home-http"
        $response = Invoke-WebRequest -Uri $dashboardUrl -UseBasicParsing -TimeoutSec 15
        if ($response.StatusCode -ne 200) {
            Write-DashboardDiagnostic $phase $step $listeners; return $false
        }
        if ($null -ne $health.job_id) {
            $step = "detail-http"
            $detailUrl = "http://127.0.0.1:8001/jobs/$($health.job_id)"
            $detailResponse = Invoke-WebRequest -Uri $detailUrl -UseBasicParsing -TimeoutSec 10
            if ($detailResponse.StatusCode -ne 200) {
                Write-DashboardDiagnostic $phase $step $listeners; return $false
            }
        }
        $step = 'listener-changed'
        $listeners = @(Get-DashboardListeners)
        $actual = if ($listeners.Count -eq 1) {
            Get-AJobProcess ([int]$listeners[0].OwningProcess) -SelectedOnly:(-not $ReuseRunning -or $null -ne $Launch)
        }
        if (-not $actual -or $actual.ProcessId -ne $owner.ProcessId -or
            $actual.CreationDate -ne $owner.CreationDate -or ($Launch -and $Launch.HasExited)) {
            Write-DashboardDiagnostic $phase $step $listeners; return $false
        }
        Write-DashboardDiagnostic $phase 'ready' $listeners
        return $true
    }
    catch {
        Write-DashboardDiagnostic $phase $step $listeners
        return $false
    }
}

if (-not (Test-DashboardReady)) {
    # Fail before stopping a still-running dashboard if the protected config is invalid.
    try { $httpsValues = if ($httpsMode) { Read-LocalHttpsCredential } else { $null } } catch { throw "Local HTTPS credential cannot be read." }
    $existingListeners = @(Get-DashboardListeners -WaitForFirst:($ReplacePublishedOnly -or $ReuseRunning))
    Write-DashboardDiagnostic "before-stop" "observed" $existingListeners
    if ($ReuseRunning -and $existingListeners.Count -gt 0) {
        throw 'An existing server is in use or unavailable; no process was stopped.'
    }
    if ($existingListeners.Count -gt 0) {
        if ($existingListeners.Count -ne 1 -or -not (Get-AJobProcess ([int]$existingListeners[0].OwningProcess))) {
            Show-LauncherError "Port 8001 belongs to a different application. AJob did not stop it. Close that application or free port 8001, then open AJob again."
            exit 1
        }
        Stop-OwnedDashboard $existingListeners[0] -PublishedOnly:$ReplacePublishedOnly
        if ((Get-DashboardListeners).Count -gt 0) {
            Show-LauncherError "Port 8001 changed owner while AJob was restarting. No additional process was stopped."
            exit 1
        }
    }
    $previousDatabaseUrl = $env:DATABASE_URL
    $previousResumeDirectory = $env:RESUME_DIRECTORY
    $previousHttpsFlag = $env:AJOB_LOCAL_JOB_HTTPS
    $previousStageAFlag = $env:AJOB_STAGE_A_DECISIONS
    $previousHttpsValues = @{}
    foreach ($name in $httpsEnvNames) { $previousHttpsValues[$name] = [Environment]::GetEnvironmentVariable($name,"Process") }
    try {
        # Explicit owner preference survives Explorer/scheduled-task stale
        # inherited environment. Missing setting preserves the prior opt-in.
        $stageAPreference = [Environment]::GetEnvironmentVariable("AJOB_STAGE_A_DECISIONS", "User")
        if ($null -ne $stageAPreference) {
            $env:AJOB_STAGE_A_DECISIONS = if ($stageAPreference -ceq "1") { "1" } else { "0" }
        }
        if ($httpsMode) {
            $values = $httpsValues
            $env:DATABASE_URL = $null
            $env:AJOB_LOCAL_JOB_HTTPS = "1"
            foreach ($name in $httpsEnvNames) { [Environment]::SetEnvironmentVariable($name,$values[$name],"Process") }
        }
        else { $env:AJOB_LOCAL_JOB_HTTPS = $null }
        if (-not $httpsMode -and (Test-Path -LiteralPath $databaseCredentialPath)) {
            $secureDatabaseUrl = ConvertTo-SecureString -String (Get-Content -LiteralPath $databaseCredentialPath -Raw -Encoding ASCII).Trim()
            $databaseUrlPointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secureDatabaseUrl)
            try { $env:DATABASE_URL = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($databaseUrlPointer) }
            finally {
                [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($databaseUrlPointer)
                $secureDatabaseUrl.Dispose()
            }
        }
        if ($ResumeDirectory) { $env:RESUME_DIRECTORY = $ResumeDirectory }
        $logRoot = Join-Path $projectRoot "data"
        New-Item -ItemType Directory -Path $logRoot -Force | Out-Null
        # Launch Python directly: -NoExit shells from older launches stayed alive
        # even after their server failed. The child inherits credentials in memory.
        $serverArguments = '-m uvicorn src.web.app:app --app-dir "{0}" --host 127.0.0.1 --port 8001' -f $appRoot
        $beforeStart = @(Get-DashboardListeners)
        if ($beforeStart.Count -gt 0) {
            Write-DashboardDiagnostic 'before-start' 'port-occupied' $beforeStart
            throw 'Dashboard port is occupied; no replacement was started.'
        }
        Write-DashboardDiagnostic 'before-start' 'port-free'
        $launchedServer = Start-Process -FilePath $pythonPath -WindowStyle Hidden -ArgumentList $serverArguments -PassThru `
            -WorkingDirectory $projectRoot `
            -RedirectStandardOutput (Join-Path $logRoot "dashboard.stdout.log") `
            -RedirectStandardError (Join-Path $logRoot "dashboard.stderr.log")
    }
    catch {
        Show-LauncherError "AJob could not start. Check the local Python setup and saved database connection for this Windows account."
        exit 1
    }
    finally {
        $env:DATABASE_URL = $previousDatabaseUrl
        $env:RESUME_DIRECTORY = $previousResumeDirectory
        $env:AJOB_LOCAL_JOB_HTTPS = $previousHttpsFlag
        $env:AJOB_STAGE_A_DECISIONS = $previousStageAFlag
        foreach ($name in $httpsEnvNames) { [Environment]::SetEnvironmentVariable($name,$previousHttpsValues[$name],"Process") }
    }

    $ready = $false
    $startupDeadline = [DateTime]::UtcNow.AddSeconds(60)
    while ([DateTime]::UtcNow -lt $startupDeadline) {
        if ($launchedServer.HasExited) { Write-DashboardDiagnostic "after-start" "process-exited"; break }
        Start-Sleep -Milliseconds 500
        if (Test-DashboardReady -Launch $launchedServer) {
            $ready = $true
            break
        }
    }
    if (-not $ready) {
        Write-DashboardDiagnostic "verify-selected" "readiness-timeout"
        # Reap only this attempt's verified venv process/child, even if it never
        # bound the port. Failed candidates must not linger beside the rollback.
        $attemptProcesses = @(Get-CimInstance Win32_Process -Filter "ParentProcessId=$($launchedServer.Id)" -ErrorAction SilentlyContinue)
        $attemptProcesses += @(Get-CimInstance Win32_Process -Filter "ProcessId=$($launchedServer.Id)" -ErrorAction SilentlyContinue)
        foreach ($attempt in $attemptProcesses) {
            $ownedAttempt = Get-AJobProcess ([int]$attempt.ProcessId)
            if ($ownedAttempt -and $ownedAttempt.CreationDate -eq $attempt.CreationDate -and
                $ownedAttempt.CreationDate -ge $launchedServer.StartTime.AddSeconds(-1) -and
                $ownedAttempt.CommandLine.Contains('--app-dir "' + $appRoot + '"')) {
                Stop-Process -Id $ownedAttempt.ProcessId -Force -ErrorAction SilentlyContinue
            }
        }
        Show-LauncherError "The AJob dashboard did not become ready. Startup details are in data/dashboard.stderr.log. No unrelated process was stopped."
        exit 1
    }
}

$activeListeners = @(Get-DashboardListeners)
if ($activeListeners.Count -eq 1 -and (Get-AJobProcess ([int]$activeListeners[0].OwningProcess))) {
    Set-Content -LiteralPath $serverPidPath -Value $activeListeners[0].OwningProcess -Encoding ASCII
}

if (-not $NoBrowser) {
    Start-Process $dashboardUrl
    # Hold the mutex after a direct browser open. NoBrowser never opens a tab
    # and the updater owns its own mutex until its eventual browser dispatch.
    Start-Sleep -Milliseconds 1500
}
}
finally {
    if ($lockAcquired) {
        [void]$launcherMutex.ReleaseMutex()
    }
    $launcherMutex.Dispose()
}
