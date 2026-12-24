# Explicit operator-only, after separately approved Auth/schema and launcher.
# Nothing contacts a server. No secret in command arguments or stdout.
param([Parameter(Mandatory=$true)][string]$DataRoot)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath $DataRoot).Path
$folder = Join-Path $root 'config'
if (-not (Test-Path -LiteralPath $folder -PathType Container)) { throw 'AJob config directory is missing.' }
if ((Get-Item -LiteralPath $folder).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Untrusted config directory.' }
$path = Join-Path $folder 'local_job_https.cred'
if (Test-Path -LiteralPath $path) { throw 'HTTPS credential already exists; back it up privately before replacement.' }
$values = [ordered]@{}
$secureValues = @()
$temporary = Join-Path $folder ('local_job_https-' + [guid]::NewGuid().ToString('N') + '.cred.tmp')
try {
    foreach ($name in @('AJOB_SUPABASE_URL','AJOB_SUPABASE_PUBLISHABLE_KEY','AJOB_SUPABASE_AUTH_EMAIL',
                        'AJOB_SUPABASE_AUTH_PASSWORD','AJOB_SUPABASE_AUTH_SUBJECT')) {
        $secure = Read-Host -Prompt $name -AsSecureString
        $secureValues += $secure
        if ($secure.Length -eq 0) { throw 'A required value is blank.' }
        $pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
        try { $values[$name] = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer) }
        finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer) }
    }
    # Sanity checks only; server-verified role/subject remains mandatory at startup.
    if ($values.AJOB_SUPABASE_URL -cnotmatch '^https://[a-z0-9-]+\.supabase\.co/?$' -or
        $values.AJOB_SUPABASE_PUBLISHABLE_KEY -cnotmatch '^sb_publishable_[A-Za-z0-9_-]+$' -or
        $values.AJOB_SUPABASE_AUTH_SUBJECT -cnotmatch '^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$') {
        throw 'HTTPS configuration format is invalid; only an official publishable key is accepted.'
    }
    $encoded = ConvertTo-SecureString -String ($values | ConvertTo-Json -Compress) -AsPlainText -Force
    try {
        $encrypted = ConvertFrom-SecureString -SecureString $encoded # Windows DPAPI CurrentUser
    }
    finally { $encoded.Dispose() }
    # Create a private ACL before writing the already encrypted payload.
    New-Item -ItemType File -Path $temporary -ErrorAction Stop | Out-Null
    $owner = [Security.Principal.WindowsIdentity]::GetCurrent().User
    $system = [Security.Principal.SecurityIdentifier]::new('S-1-5-18')
    $acl = [Security.AccessControl.FileSecurity]::new()
    $acl.SetOwner($owner)
    $acl.SetAccessRuleProtection($true,$false)
    foreach ($sid in @($owner,$system)) {
        $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($sid,'FullControl','Allow'))
    }
    Set-Acl -LiteralPath $temporary -AclObject $acl
    [IO.File]::WriteAllText($temporary,$encrypted,[Text.Encoding]::ASCII)
    Move-Item -LiteralPath $temporary -Destination $path -ErrorAction Stop
    Write-Output 'Protected HTTPS credential saved. No server restarted.'
}
catch { throw 'Could not save protected HTTPS credential. No server was restarted.' }
finally {
    foreach ($secure in $secureValues) { $secure.Dispose() }
    $values.Clear()
    if (Test-Path -LiteralPath $temporary -PathType Leaf) { Remove-Item -LiteralPath $temporary -ErrorAction SilentlyContinue }
}
