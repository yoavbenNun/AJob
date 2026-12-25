# Explicit owner-only one-time provisioning. No API/key read/network.
param(
    [Parameter(Mandatory=$true)][string]$Python,
    [switch]$ApproveFiveDollarBudget
)
$ErrorActionPreference = 'Stop'
if (-not $ApproveFiveDollarBudget) { throw 'Explicit owner approval is required.' }
$code = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$pythonExe = (Resolve-Path -LiteralPath $Python).Path
if (-not (Test-Path -LiteralPath $pythonExe -PathType Leaf)) { throw 'Python executable not found.' }
$parent = [Environment]::GetFolderPath('LocalApplicationData')
if (-not $parent -or (Get-Item -LiteralPath $parent).Attributes -band [IO.FileAttributes]::ReparsePoint) {
    throw 'Invalid local application directory.'
}
$folder = Join-Path $parent 'AJobApplyPrivate'
if (-not (Test-Path -LiteralPath $folder)) {
    New-Item -ItemType Directory -Path $folder -ErrorAction Stop | Out-Null
    $owner = [Security.Principal.WindowsIdentity]::GetCurrent().User
    $system = [Security.Principal.SecurityIdentifier]::new('S-1-5-18')
    $acl = [Security.AccessControl.DirectorySecurity]::new()
    $acl.SetOwner($owner)
    $acl.SetAccessRuleProtection($true,$false)
    foreach ($sid in @($owner,$system)) {
        $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
            $sid,'FullControl','ContainerInherit,ObjectInherit','None','Allow'))
    }
    Set-Acl -LiteralPath $folder -AclObject $acl
}
# Existing folder is never changed; runtime validates owner-only ACL.
# Existing ledger is never replaced or truncated.
Push-Location -LiteralPath $code
try {
    & $pythonExe -E -s -c 'from src.resume.openai_ordering import BudgetLedger, windows_budget_path; BudgetLedger.initialize(windows_budget_path(), approved=True); print("Private local $5 reservation allowance initialized; no API request made.")'
    if ($LASTEXITCODE -ne 0) { throw 'Unable to initialize the private allowance; no key read.' }
} finally { Pop-Location }
