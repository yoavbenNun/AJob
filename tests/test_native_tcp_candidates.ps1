# Real Windows native helper on disposable synthetic sockets only; no AJob port.
$ErrorActionPreference='Stop'
function Assert($Condition,$Message) { if(-not $Condition){throw $Message} }
$definitions=@(foreach($file in 'launch_published_dashboard.ps1','update_dashboard_runtime.ps1'){
    $tokens=$null;$errors=$null
    $ast=[Management.Automation.Language.Parser]::ParseFile((Join-Path $PSScriptRoot ('../scripts/'+$file)),[ref]$tokens,[ref]$errors)
    Assert (-not $errors) 'Bootstrap script must parse'
    $fn=$ast.Find({param($node) $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Get-NativeTcpCandidates'},$true)
    Assert $fn 'Missing native helper'
    $fn.Extent.Text
})
Assert ($definitions.Count -eq 2 -and $definitions[0] -ceq $definitions[1]) 'Both independently installed bootstrap scripts must use identical native code'
. ([scriptblock]::Create($definitions[0]))

# Force the unavailable-native path before compiling the genuine provider.
function Add-Type { param($TypeDefinition,$ErrorAction) throw 'Synthetic native API unavailable' }
Assert (@(Get-NativeTcpCandidates 12345).Count -eq 0) 'Native failure must return no positive evidence'
Remove-Item Function:\Add-Type

$listeners=@()
$child=$null
try {
    # Bind only OS-selected temporary ports. Exercise each address family and
    # wildcard/loopback binding, all identified by this exact process.
    foreach($address in @([Net.IPAddress]::Loopback,[Net.IPAddress]::Any,[Net.IPAddress]::IPv6Loopback,[Net.IPAddress]::IPv6Any)){
        $listener=[Net.Sockets.TcpListener]::new($address,0)
        if($address.AddressFamily -eq [Net.Sockets.AddressFamily]::InterNetworkV6){$listener.Server.DualMode=$false}
        $listener.Start()
        $listeners+=$listener
    }
    # A second process on the same port across address families must never be
    # hidden by the fast path. Child receives a close signal and exits itself.
    $port=([Net.IPEndPoint]$listeners[0].LocalEndpoint).Port
    $childCode=@"
`$l=[Net.Sockets.TcpListener]::new([Net.IPAddress]::IPv6Loopback,$port)
`$l.Server.DualMode=`$false
try { `$l.Start(); [Console]::WriteLine(`$PID); [void][Console]::In.ReadLine() } finally { `$l.Stop() }
"@
    $psi=[Diagnostics.ProcessStartInfo]::new()
    $psi.FileName=Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $psi.Arguments='-NoProfile -NonInteractive -EncodedCommand '+[Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($childCode))
    $psi.UseShellExecute=$false;$psi.CreateNoWindow=$true;$psi.RedirectStandardInput=$true;$psi.RedirectStandardOutput=$true
    $child=[Diagnostics.Process]::Start($psi)
    $line=$child.StandardOutput.ReadLineAsync()
    Assert ($line.Wait(10000)) 'Synthetic listener child failed to start'
    $childId=[int]$line.Result
    Assert ($childId -eq $child.Id -and $childId -ne $PID) 'Synthetic second owner must be a distinct exact process'
    foreach($listener in $listeners){
        $localPort=([Net.IPEndPoint]$listener.LocalEndpoint).Port
        $expected=if($localPort -eq $port){@($PID,$childId)|Sort-Object}else{@($PID)}
        for($i=0;$i -lt 3;$i++){
            $native=@(Get-NativeTcpCandidates $localPort|Select-Object -ExpandProperty OwningProcess|Sort-Object)
            Assert (($native -join ',') -eq ($expected -join ',')) "Native candidate set must include all synthetic owners"
            # CIM may transiently miss a listening row on Windows; do not
            # accept a conflicting nonempty candidate set during comparison.
            $cim=@()
            for($retry=0;$retry -lt 3;$retry++){
                try {
                    $cim=@(Get-NetTCPConnection -LocalPort $localPort -ErrorAction Stop |
                        Where-Object {$_.OwningProcess -gt 0 -and $_.CimInstanceProperties['State'].Value -in @(0,2)} |
                        Select-Object -ExpandProperty OwningProcess -Unique|Sort-Object)
                } catch {
                    if ($_.FullyQualifiedErrorId -notlike 'CmdletizationQuery_NotFound_LocalPort,*') { throw }
                    $cim=@()
                }
                if($cim.Count){break}
                Start-Sleep -Milliseconds 100
            }
            Assert (($cim -join ',') -eq ($expected -join ',')) 'Native and CIM must agree on stable synthetic owner sets'
        }
    }
    # Parser fixture directly exercises the exact raw-state/PID predicate,
    # including state 0, PID 0, duplicate PID, and established/TIME_WAIT rows.
    $parse=[AJobNativeTcpOwnerTableV1].GetMethod('ReadCandidates',[Reflection.BindingFlags]'NonPublic,Static')
    Assert $parse 'Native bounded table parser must be independently testable'
    foreach($layout in @(@{size=24;port=8;state=0;pid=20},@{size=56;port=20;state=48;pid=52})){
        $rows=@(@(0,42),@(2,42),@(2,84),@(0,0),@(2,0),@(6,99),@(11,123))
        $size=4+$layout.size*$rows.Count
        $buf=[Runtime.InteropServices.Marshal]::AllocHGlobal($size)
        try {
            $zeros=[byte[]]::new($size)
            [Runtime.InteropServices.Marshal]::Copy($zeros,0,$buf,$size)
            [Runtime.InteropServices.Marshal]::WriteInt32($buf,$rows.Count)
            for($i=0;$i -lt $rows.Count;$i++){
                $offset=4+$i*$layout.size
                # 8001 in the low 16 bits in network byte order.
                [Runtime.InteropServices.Marshal]::WriteInt32($buf,$offset+$layout.port,16671)
                [Runtime.InteropServices.Marshal]::WriteInt32($buf,$offset+$layout.state,$rows[$i][0])
                [Runtime.InteropServices.Marshal]::WriteInt32($buf,$offset+$layout.pid,$rows[$i][1])
            }
            $owners=[Collections.Generic.HashSet[int]]::new()
            $args=[object[]]@($buf,[uint32]$size,[int]8001,[int]$layout.size,[int]$layout.port,[int]$layout.state,[int]$layout.pid,$owners)
            [void]$parse.Invoke($null,$args)
            Assert ((@($owners|Sort-Object)-join ',') -eq '42,84') 'Native parser must preserve candidate semantics and dedupe'
            $invalid=$false
            try { $args[1]=[uint32]4; [void]$parse.Invoke($null,$args) } catch { $invalid=$true }
            Assert $invalid 'Truncated native table must fail closed, not appear free'
        } finally { [Runtime.InteropServices.Marshal]::FreeHGlobal($buf) }
    }
}
finally {
    foreach($listener in $listeners){$listener.Stop()}
    if($child){
        try {$child.StandardInput.WriteLine('close');$child.StandardInput.Close();Assert ($child.WaitForExit(5000)) 'Synthetic listener child failed to close'} finally {$child.Dispose()}
    }
}
'PASS: Windows native TCP owner candidates, IPv4/IPv6, ambiguity, parser and failure'
exit 0
