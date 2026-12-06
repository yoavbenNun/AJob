# Offline PowerShell 5/7 coverage of environment preparation and two-interpreter
# rollback. Git/pip/launches are synthetic and no network is used.
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '../scripts/update_dashboard_runtime.ps1') -LibraryOnly
$temp = Join-Path ([IO.Path]::GetTempPath()) ('ajob-release-pair-' + [guid]::NewGuid().ToString('N'))
$sha = 'a' * 40
$oldSha = 'b' * 40
$candidate = Join-Path $temp ".local-runtime\releases\$sha"
$oldCode = Join-Path $temp ".local-runtime\releases\$oldSha"
try {
    [IO.Directory]::CreateDirectory($candidate) | Out-Null
    $requirements = Join-Path $candidate requirements.txt
    Set-Content -LiteralPath $requirements 'opentelemetry-api>=1.45.3,<1.46'
    $expected = Get-ReleaseRuntimePython $temp $sha
    $legacy = Get-LegacyRuntimePython $temp
    $previous = Get-ReleaseRuntimePython $temp $oldSha
    $script:commands = @()
    function Invoke-RuntimeCommand($File, $Arguments, $Seconds) {
        $script:commands += @{file=$File; args=$Arguments}
        if ($Arguments -contains 'venv') {
            [IO.Directory]::CreateDirectory((Split-Path $expected -Parent)) | Out-Null
            [IO.File]::WriteAllText($expected, 'synthetic interpreter')
        }
    }
    function Assert($condition, $message) { if (-not $condition) { throw $message } }
    Assert ((Prepare-RuntimePython $temp $sha $candidate) -eq $expected) 'Wrong environment selected'
    Assert ($script:commands.Count -eq 3 -and $script:commands[0].file -eq $legacy) 'New environment must use base bootstrap and check dependencies'
    Assert ($script:commands[1].file -eq $expected -and $script:commands[1].args -contains '--only-binary=:all:' -and $script:commands[1].args -contains 'https://pypi.org/simple') 'Installation must be wheel-only from PyPI into release environment'
    Assert ((Prepare-RuntimePython $temp $sha $candidate) -eq $expected -and $script:commands.Count -eq 4) 'Ready matching venv must be reused without reinstall'
    Set-Content -LiteralPath $requirements '--extra-index-url https://example.test/'
    $blocked = $false
    try { Prepare-RuntimePython $temp $sha $candidate } catch { $blocked = $true }
    Assert ($blocked -and $script:commands.Count -eq 4) 'Alternate index must be blocked before invoking pip'
    Set-Content -LiteralPath $requirements 'opentelemetry-api>=1.43,<1.46'
    $blocked = $false
    try { Prepare-RuntimePython $temp $sha $candidate } catch { $blocked = $true }
    Assert ($blocked -and $script:commands.Count -eq 4) 'Mismatched receipt must leave existing environment untouched'
    $partial = Get-ReleaseRuntimePython $temp ('c' * 40)
    [IO.Directory]::CreateDirectory((Split-Path $partial -Parent)) | Out-Null
    $blocked = $false
    try { Prepare-RuntimePython $temp ('c' * 40) $candidate } catch { $blocked = $true }
    Assert ($blocked -and (Test-Path (Split-Path $partial -Parent)) -and $script:commands.Count -eq 4) 'Incomplete environment must never be overwritten'

    $script:started = @()
    $script:pointer = $null
    $script:failPublish = $true
    function Start-Runtime($Launcher, $Root, $Code, $Python, [switch]$PublishedOnly) {
        Assert $PublishedOnly 'Any release or rollback must protect external/development listeners'
        $script:started += @($Code, $Python)
    }
    function Save-RuntimeVersion($Path, $Version) {
        if ($script:failPublish) { throw 'synthetic write refusal' }
        $script:pointer = $Version
    }
    $version = @{commit=$oldSha; code_root=$oldCode; python=$previous}
    Assert (-not (Activate-Runtime $version $candidate $sha 'launcher' $temp 'pointer' $expected)) 'Publication failure must roll back'
    Assert ($script:started[-2] -eq $oldCode -and $script:started[-1] -eq $previous -and $null -eq $script:pointer) 'Rollback must restart old code with its own interpreter'
    $script:failPublish = $false
    Assert (Activate-Runtime $version $candidate $sha 'launcher' $temp 'pointer' $expected) 'Publication must succeed after verified launch'
    Assert ($script:pointer.python -eq $expected -and $script:pointer.previous_python -eq $previous) 'Pointer must preserve both environment paths'
    Write-Output 'PASS: release environment and two-interpreter activation/rollback'
}
finally { Remove-Item -LiteralPath $temp -Recurse -Force -ErrorAction SilentlyContinue }
