param(
    [string]$DataRoot = "",
    [string]$ResumeDirectory = "",
    [switch]$NoBrowser,
    [switch]$NonInteractive,
    [switch]$LibraryOnly
)

$ErrorActionPreference = 'Stop'
# Desktop Windows PowerShell may not auto-discover Get-FileHash. Resolve its
# module from this shell's PSHOME instead of relying on session discovery.
Import-Module (Join-Path $PSHOME 'Modules\Microsoft.PowerShell.Utility\Microsoft.PowerShell.Utility.psd1')

function Invoke-RuntimeCommand([string]$File, [string[]]$Arguments, [int]$Seconds = 8, [switch]$IgnoreOutput) {
    $info = New-Object Diagnostics.ProcessStartInfo
    $info.FileName = $File
    $info.Arguments = ($Arguments | ForEach-Object { '"' + $_.Replace('"', '\"') + '"' }) -join ' '
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    $process = New-Object Diagnostics.Process
    $process.StartInfo = $info
    try {
        [void]$process.Start()
        $output = $process.StandardOutput.ReadToEndAsync()
        $errors = $process.StandardError.ReadToEndAsync()
        if (-not $process.WaitForExit($Seconds * 1000)) {
            # Terminate only this updater-owned command tree, never a server.
            & "$env:SystemRoot\System32\taskkill.exe" /PID $process.Id /T /F 2>$null | Out-Null
            throw 'Runtime command timed out.'
        }
        if ($process.ExitCode -ne 0) { throw 'Runtime command failed.' }
        # A detached server can inherit a pipe handle after its launcher exits.
        # Startup is signalled by exit status/readiness, not stdout reaching EOF.
        if ($IgnoreOutput) { return '' }
        if (-not $output.Wait(2000)) { throw 'Runtime command output timed out.' }
        return $output.GetAwaiter().GetResult().Trim()
    }
    finally { $process.Dispose() }
}

function Get-PublicRuntimeApi([string]$Path) {
    if ($Path -notmatch '^git/ref/heads/main$|^actions/workflows/(ci|security)\.yml/runs\?branch=main&event=push&head_sha=[0-9a-f]{40}&per_page=1$') {
        throw 'Unexpected GitHub API endpoint.'
    }
    $tls = [Net.ServicePointManager]::SecurityProtocol
    try {
        # Windows PowerShell/.NET Framework may inherit a legacy TLS default.
        if ($PSVersionTable.PSEdition -eq 'Desktop') {
            [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        }
        Invoke-RestMethod -Uri ('https://api.github.com/repos/yoavbenNun/AJob/' + $Path) `
            -Headers @{ Accept='application/vnd.github+json'; 'X-GitHub-Api-Version'='2022-11-28' } `
            -UserAgent 'AJob-Windows-Runtime' -TimeoutSec 8 -MaximumRedirection 0 -UseBasicParsing -ErrorAction Stop
    }
    finally { [Net.ServicePointManager]::SecurityProtocol = $tls }
}

function Get-ApprovedRuntimeSha([string]$Current) {
    $sha = (Get-PublicRuntimeApi 'git/ref/heads/main').object.sha
    if ($sha -cnotmatch '^[0-9a-f]{40}$') { throw 'Invalid main SHA.' }
    if ($sha -ceq $Current) { return $null }
    foreach ($workflow in @('ci.yml', 'security.yml')) {
        $endpoint = "actions/workflows/$workflow/runs?branch=main&event=push&head_sha=$sha&per_page=1"
        $response = Get-PublicRuntimeApi $endpoint
        $runs = @($response.workflow_runs)
        if ($runs.Count -ne 1 -or $runs[0].head_sha -cne $sha -or
            $runs[0].head_branch -cne 'main' -or $runs[0].event -cne 'push' -or
            $runs[0].status -cne 'completed' -or $runs[0].conclusion -cne 'success') {
            return $null
        }
    }
    return $sha
}

function Prepare-Runtime([string]$Root, [string]$Sha) {
    if ($Sha -cnotmatch '^[0-9a-f]{40}$') { throw 'Invalid release SHA.' }
    $git = (Get-Command git -ErrorAction Stop).Source
    $repo = Join-Path $Root 'repository.git'
    if (-not (Test-Path -LiteralPath $repo)) { [void](Invoke-RuntimeCommand $git @('init', '--bare', $repo)) }
    $candidate = Join-Path (Join-Path $Root 'releases') $Sha
    if (-not (Test-Path -LiteralPath $candidate)) {
        $savedPrompt = $env:GIT_TERMINAL_PROMPT
        $savedAskPass = $env:GIT_ASKPASS
        try {
            $env:GIT_TERMINAL_PROMPT = '0'
            $env:GIT_ASKPASS = $null
            [void](Invoke-RuntimeCommand $git @('-c', 'credential.helper=', '-c', 'core.askPass=', '--git-dir', $repo, 'fetch', '--depth=1', 'https://github.com/yoavbenNun/AJob.git', 'main') 45)
        }
        finally {
            $env:GIT_TERMINAL_PROMPT = $savedPrompt
            $env:GIT_ASKPASS = $savedAskPass
        }
        $fetched = Invoke-RuntimeCommand $git @('--git-dir', $repo, 'rev-parse', 'FETCH_HEAD')
        if ($fetched -ne $Sha) { throw 'main changed during preparation; defer update.' }
        [void](Invoke-RuntimeCommand $git @('--git-dir', $repo, 'worktree', 'add', '--detach', $candidate, $Sha) 20)
    }
    $actual = Invoke-RuntimeCommand $git @('-C', $candidate, 'rev-parse', 'HEAD')
    $dirty = Invoke-RuntimeCommand $git @('-C', $candidate, 'status', '--porcelain', '--untracked-files=all')
    if ($actual -ne $Sha -or $dirty) { throw 'Candidate runtime is not clean.' }
    return $candidate
}

function Get-LegacyRuntimePython([string]$Root) {
    Join-Path $Root '.venv\Scripts\python.exe'
}

function Get-ReleaseRuntimePython([string]$Root, [string]$Sha) {
    if ($Sha -cnotmatch '^[0-9a-f]{40}$') { throw 'Invalid release SHA.' }
    Join-Path $Root ".local-runtime\environments\$Sha\Scripts\python.exe"
}

function Get-VersionRuntimePython($Version, [string]$Root, [switch]$Previous) {
    $property = if ($Previous) { 'previous_python' } else { 'python' }
    $commit = if ($Previous) { $Version.previous_commit } else { $Version.commit }
    $code = if ($Previous) { $Version.previous_code_root } else { $Version.code_root }
    $legacy = Get-LegacyRuntimePython $Root
    if (-not $Version.$property -or $Version.$property -ieq $legacy) { return $legacy }
    $releasePython = Get-ReleaseRuntimePython $Root $commit
    $releaseCode = Join-Path $Root ".local-runtime\releases\$commit"
    if ($Version.$property -ine $releasePython -or $code -ine $releaseCode) { throw 'Invalid interpreter/code pair.' }
    return $releasePython
}

function Prepare-RuntimePython([string]$Root, [string]$Sha, [string]$Candidate) {
    $python = Get-ReleaseRuntimePython $Root $Sha
    $venv = Split-Path (Split-Path $python -Parent) -Parent
    $legacy = Get-LegacyRuntimePython $Root
    $manifest = Join-Path $Candidate 'requirements.txt'
    if (-not (Test-Path -LiteralPath $manifest -PathType Leaf)) { throw 'Release dependency manifest is missing.' }
    # Only ordinary PyPI requirements are supported. No requirement-file options,
    # alternate indexes, VCS/direct URLs, local wheels or continuations.
    foreach ($line in (Get-Content -LiteralPath $manifest)) {
        if ($line -match '^\s*(#|$)') { continue }
        if ($line -cnotmatch '^\s*[A-Za-z0-9][A-Za-z0-9._-]*(?:\[[A-Za-z0-9._,-]+\])?(?:[<>=!~]+[A-Za-z0-9.*+_-]+(?:,[<>=!~]+[A-Za-z0-9.*+_-]+)*)?\s*$') {
            throw 'Unsupported release dependency specification.'
        }
    }
    $complete = Join-Path $venv 'ajob-prepared.sha'
    $manifestHash = (Get-FileHash -LiteralPath $manifest -Algorithm SHA256).Hash
    $receipt = "$Sha $manifestHash"
    if (Test-Path -LiteralPath $complete -PathType Leaf) {
        if ((Get-Content -LiteralPath $complete -Raw).Trim() -cne $receipt -or
            -not (Test-Path -LiteralPath $python -PathType Leaf)) { throw 'Invalid release environment receipt.' }
        [void](Invoke-RuntimeCommand $python @('-I','-m','pip','--isolated','check') 45)
        return $python
    }
    # Never clear or replace a pre-existing environment (even a failed/partial
    # install): it may contain user files or be serving an interrupted update.
    if (Test-Path -LiteralPath $venv) { throw 'Incomplete release environment requires local inspection.' }
    [void](Invoke-RuntimeCommand $legacy @('-I','-m','venv',$venv) 90)
    $priorConfig = $env:PIP_CONFIG_FILE
    try {
        $env:PIP_CONFIG_FILE = 'nul'
        [void](Invoke-RuntimeCommand $python @('-I','-m','pip','--isolated','--disable-pip-version-check','install',
            '--no-input','--no-cache-dir','--index-url','https://pypi.org/simple',
            '--only-binary=:all:','-r',$manifest) 300)
        [void](Invoke-RuntimeCommand $python @('-I','-m','pip','--isolated','check') 45)
    }
    finally { $env:PIP_CONFIG_FILE = $priorConfig }
    [IO.File]::WriteAllText($complete, $receipt)
    return $python
}

function Save-RuntimeVersion([string]$Path, $Version) {
    $temporary = $Path + '.' + [guid]::NewGuid().ToString('N') + '.tmp'
    try {
        $Version | ConvertTo-Json | Set-Content -LiteralPath $temporary -Encoding UTF8
        [IO.File]::Replace($temporary, $Path, [NullString]::Value)
    }
    finally { if (Test-Path -LiteralPath $temporary) { Remove-Item -LiteralPath $temporary } }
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

function Get-RuntimeListeners([switch]$WaitForFirst) {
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
                    throw 'Runtime listener enumeration failed.'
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

function Start-Runtime([string]$Launcher, [string]$Root, [string]$Code, [string]$Python, [switch]$Reuse, [switch]$PublishedOnly) {
    $arguments = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $Launcher,
                   '-DataRoot', $Root, '-RuntimeCodeRoot', $Code, '-NoBrowser', '-NonInteractive')
    if ($Python) { $arguments += @('-RuntimePython', $Python) }
    if ($Reuse) { $arguments += '-ReuseRunning' }
    if ($PublishedOnly) { $arguments += '-ReplacePublishedOnly' }
    if ($ResumeDirectory) { $arguments += @('-ResumeDirectory', $ResumeDirectory) }
    [void](Invoke-RuntimeCommand "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" $arguments 90 -IgnoreOutput)
    # Independently verify every launch, including reuse.
    # A concurrent legacy launcher can release the child with exit 0 without
    # starting our code. Never publish based on that exit status alone.
    $listeners = @(Get-RuntimeListeners -WaitForFirst)
    if ($listeners.Count -ne 1) { throw 'Selected runtime has no unique listener.' }
    $owner = Get-CimInstance Win32_Process -Filter "ProcessId=$($listeners[0].OwningProcess)" -ErrorAction Stop
    $signature = '(?i)(?:^|\s)-m\s+uvicorn\s+src\.web\.app:app(?:\s|$)'
    if ($owner.CommandLine -notmatch $signature -or
        $owner.CommandLine -notmatch '(?:^|\s)--host\s+127\.0\.0\.1(?:\s|$)' -or
        $owner.CommandLine -notmatch '(?:^|\s)--port\s+8001(?:\s|$)') {
        throw 'Selected listener is not an AJob server.'
    }
    if (-not $Python) { $Python = Get-LegacyRuntimePython $Root }
    if ($owner.ExecutablePath -ine $python) {
        $parent = Get-CimInstance Win32_Process -Filter "ProcessId=$($owner.ParentProcessId)" -ErrorAction Stop
        if (-not $parent -or $parent.ExecutablePath -ine $python -or
            ($parent.CommandLine -replace '^\s*(?:"[^"]+"|\S+)\s*', '') -ine
                ($owner.CommandLine -replace '^\s*(?:"[^"]+"|\S+)\s*', '') -or
            $parent.CreationDate -gt $owner.CreationDate) {
            throw 'Selected listener interpreter cannot be verified.'
        }
    }
    if ($owner.CommandLine -notmatch '(?:^|\s)--app-dir\s+(?:"([^"]+)"|(\S+))') { throw 'Runtime directory cannot be verified.' }
    $runningCode = if ($Matches[1]) { $Matches[1] } else { $Matches[2] }
    $runningCode = [IO.Path]::GetFullPath($runningCode).TrimEnd('\')
    $runtimeRoot = Join-Path $Root '.local-runtime'
    $releasePrefix = (Join-Path $runtimeRoot 'releases') + '\'
    if ($runningCode -ine (Join-Path $runtimeRoot 'code') -and
        -not $runningCode.StartsWith($releasePrefix, [StringComparison]::OrdinalIgnoreCase)) {
        throw 'Selected listener is outside the published runtime.'
    }
    if (-not $Reuse -and [IO.Path]::GetFullPath($runningCode).TrimEnd('\') -ine [IO.Path]::GetFullPath($Code).TrimEnd('\')) {
        throw 'A different runtime is listening.'
    }
    $health = Invoke-RestMethod 'http://127.0.0.1:8001/health' -TimeoutSec 6
    if ($health.name -ne 'AJob' -or $health.status -ne 'ok') { throw 'Selected runtime is unhealthy.' }
}

function Test-RuntimeImport([string]$Python, [string]$Candidate) {
    # No cloud configuration, user files or live database in the preparation probe.
    $probe = 'import os,sys,tempfile; os.environ.pop("DATABASE_URL",None); os.environ.pop("RESUME_DIRECTORY",None); temporary=tempfile.TemporaryDirectory(); os.chdir(temporary.name); sys.path.insert(0,sys.argv[1]); from src.web.app import app; from fastapi.testclient import TestClient; client=TestClient(app,base_url="http://127.0.0.1"); assert client.get("/health").status_code==200; assert client.get("/").status_code==200'
    [void](Invoke-RuntimeCommand $Python @('-I', '-c', $probe, $Candidate) 20)
}

function Start-CurrentRuntime($Version, [string]$Launcher, [string]$Root, [string]$VersionPath, [switch]$PublishedOnly) {
    try { Start-Runtime $Launcher $Root $Version.code_root -Python (Get-VersionRuntimePython $Version $Root) -PublishedOnly:$PublishedOnly }
    catch {
        if (-not $Version.previous_code_root -or $Version.previous_code_root -eq $Version.code_root) { throw }
        Start-Runtime $Launcher $Root $Version.previous_code_root -Python (Get-VersionRuntimePython $Version $Root -Previous) -PublishedOnly:$PublishedOnly
        $restored = [ordered]@{commit=$Version.previous_commit; code_root=$Version.previous_code_root;
            previous_commit=$Version.commit; previous_code_root=$Version.code_root;
            data_working_directory=$Root; python=(Get-VersionRuntimePython $Version $Root -Previous); previous_python=(Get-VersionRuntimePython $Version $Root)}
        Save-RuntimeVersion $VersionPath $restored
    }
}

function Activate-Runtime($Version, [string]$Candidate, [string]$Sha, [string]$Launcher, [string]$Root, [string]$VersionPath, [string]$CandidatePython) {
    try {
        Start-Runtime $Launcher $Root $Candidate -Python $CandidatePython -PublishedOnly
        $next = [ordered]@{commit=$Sha; code_root=$Candidate; previous_commit=$Version.commit;
            previous_code_root=$Version.code_root; data_working_directory=$Root; python=$CandidatePython; previous_python=(Get-VersionRuntimePython $Version $Root)}
        Save-RuntimeVersion $VersionPath $next
        return $true
    }
    catch {
        # The old pointer remains intact until candidate readiness AND atomic publish.
        Start-CurrentRuntime $Version $Launcher $Root $VersionPath -PublishedOnly
        return $false
    }
}

function Invoke-UpdateCycle($Version, [string]$Runtime, [string]$Launcher, [string]$Root, [string]$VersionPath) {
    # Prepare and validate before the published launcher may replace an owned
    # listener. Foreign listeners are still refused by the launcher itself.
    $candidate = $null
    try {
        $sha = Get-ApprovedRuntimeSha $Version.commit
        if ($sha) {
            $git = (Get-Command git -ErrorAction Stop).Source
            if (Invoke-RuntimeCommand $git @('-C', $Version.code_root, 'status', '--porcelain', '--untracked-files=all')) {
                throw 'Active runtime has local changes; defer update.'
            }
            $prepared = Prepare-Runtime $Runtime $sha
            $candidatePython = Prepare-RuntimePython $Root $sha $prepared
            Test-RuntimeImport $candidatePython $prepared
            if ((Get-ApprovedRuntimeSha $Version.commit) -cne $sha) { throw 'main or its checks changed during preparation.' }
            $candidate = $prepared
        }
    }
    catch { Write-Output 'Update unavailable; using the existing AJob runtime.' }
    if ($candidate) {
        # Start-Runtime delegates replacement to the ownership-checking launcher;
        # Activate-Runtime preserves the old pointer and restarts it on failure.
        [void](Activate-Runtime $Version $candidate $sha $Launcher $Root $VersionPath $candidatePython)
    }
    elseif (@(Get-RuntimeListeners).Count) {
        try { Start-Runtime $Launcher $Root $Version.code_root -Python (Get-VersionRuntimePython $Version $Root) -Reuse }
        catch {
            # An interruption after candidate start but before publication may
            # leave a different interpreter listening. Recover the saved pair;
            # ownership checks still refuse development or unknown processes.
            Start-CurrentRuntime $Version $Launcher $Root $VersionPath -PublishedOnly
        }
    }
    else { Start-CurrentRuntime $Version $Launcher $Root $VersionPath -PublishedOnly }
}

if ($LibraryOnly) { return }

$root = if ($DataRoot) { (Resolve-Path -LiteralPath $DataRoot).Path } else { (Resolve-Path (Join-Path $PSScriptRoot '..')).Path }
$runtime = Join-Path $root '.local-runtime'
$versionPath = Join-Path $runtime 'runtime-version.json'
$launcher = Join-Path $runtime 'launch_published_dashboard.ps1'
$mutex = New-Object Threading.Mutex($false, 'Local\AJobRuntimeUpdate')
$locked = $false
try {
    try { $locked = $mutex.WaitOne([TimeSpan]::Zero) }
    catch [Threading.AbandonedMutexException] { $locked = $true }
    if (-not $locked) { exit 0 }
    $version = Get-Content -LiteralPath $versionPath -Raw | ConvertFrom-Json
    Invoke-UpdateCycle $version $runtime $launcher $root $versionPath
    if (-not $NoBrowser) { Start-Process 'http://127.0.0.1:8001/' }
    Start-Sleep -Milliseconds 1500
}
catch {
    $failure = [ordered]@{time=[DateTime]::UtcNow.ToString('o'); category=$_.FullyQualifiedErrorId; line=$_.InvocationInfo.ScriptLineNumber}
    $failure | ConvertTo-Json -Compress | Add-Content -LiteralPath (Join-Path $root 'data\runtime-updater.log') -Encoding UTF8
    if ($NonInteractive) { Write-Output 'AJob could not start; see data/runtime-updater.log and data/dashboard.stderr.log.' }
    else {
        Add-Type -AssemblyName PresentationFramework
        [Windows.MessageBox]::Show('AJob could not start. See data/runtime-updater.log and data/dashboard.stderr.log.', 'AJob') | Out-Null
    }
    exit 1
}
finally {
    if ($locked) { [void]$mutex.ReleaseMutex() }
    $mutex.Dispose()
}
