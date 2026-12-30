param(
    [Parameter(Mandatory=$true)][string]$DesktopRoot,
    [Parameter(Mandatory=$true)][string]$SettingsPath,
    [switch]$UseDesktopResume
)

# Foreground child, designed to be supervised by a separate current-user task.
# Does not touch the desktop launcher, port 8001, Tailscale, or stored jobs.
$ErrorActionPreference = 'Stop'
$envBefore = @{}
$secureDsn = $null
$dsnPointer = [IntPtr]::Zero
$locationPushed = $false
$exitCode = 1
try {
    $desktop = (Resolve-Path -LiteralPath $DesktopRoot).Path
    $code = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
    $python = Join-Path $desktop '.venv\Scripts\python.exe'
    $credential = Join-Path $desktop 'config\database_url.cred'
    if (!(Test-Path -LiteralPath $python -PathType Leaf) -or
        !(Test-Path -LiteralPath $credential -PathType Leaf)) {
        throw 'The existing desktop runtime or its current-user credential is unavailable.'
    }
    $settings = Get-Content -LiteralPath $SettingsPath -Raw -Encoding UTF8 | ConvertFrom-Json
    if (!$settings.host -or !$settings.owner_login -or
        ($settings.PSObject.Properties.Name | Where-Object { $_ -notin @('host', 'owner_login') })) {
        throw 'The settings file must contain only host and owner_login.'
    }
    Import-Module (Join-Path $PSHOME 'Modules\Microsoft.PowerShell.Security\Microsoft.PowerShell.Security.psd1')
    $secureDsn = ConvertTo-SecureString -String (Get-Content -LiteralPath $credential -Raw -Encoding ASCII).Trim()
    $dsnPointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secureDsn)
    foreach ($name in @('AJOB_MOBILE_HOST', 'AJOB_MOBILE_USER', 'AJOB_MOBILE_DATABASE_URL', 'AJOB_MOBILE_SQLITE_PATH',
                        'AJOB_MOBILE_USE_DESKTOP_RESUME', 'AJOB_MOBILE_DESKTOP_RESUME_DIRECTORY',
                        'AJOB_MOBILE_DESKTOP_ROOT', 'AJOB_STAGE_A_DECISIONS')) {
        $envBefore[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
    }
    # Same explicit owner-level opt-in as the desktop launcher. Do not infer
    # it from the scanner, network or the presence of decision columns.
    $stageAPreference = [Environment]::GetEnvironmentVariable("AJOB_STAGE_A_DECISIONS", "User")
    if ($null -ne $stageAPreference) {
        $env:AJOB_STAGE_A_DECISIONS = if ($stageAPreference -ceq "1") { "1" } else { "0" }
    }
    $env:AJOB_MOBILE_DESKTOP_ROOT = $desktop
    $env:AJOB_MOBILE_HOST = [string]$settings.host
    $env:AJOB_MOBILE_USER = [string]$settings.owner_login
    $env:AJOB_MOBILE_DATABASE_URL = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($dsnPointer)
    Remove-Item Env:AJOB_MOBILE_SQLITE_PATH -ErrorAction SilentlyContinue
    Remove-Item Env:AJOB_MOBILE_USE_DESKTOP_RESUME, Env:AJOB_MOBILE_DESKTOP_RESUME_DIRECTORY -ErrorAction SilentlyContinue
    if ($UseDesktopResume) {
        $env:AJOB_MOBILE_USE_DESKTOP_RESUME = '1'
        try {
            $resumeSettings = Join-Path $desktop 'config\local_settings.txt'
            $configuredDirectory = (Get-Content -LiteralPath $resumeSettings -Raw -Encoding UTF8).Trim()
            # Only a single existing local absolute directory from desktop settings.
            if ($configuredDirectory -match '^[A-Za-z]:[\\/]' -and $configuredDirectory -notmatch '[\r\n]' -and
                (Test-Path -LiteralPath $configuredDirectory -PathType Container)) {
                $env:AJOB_MOBILE_DESKTOP_RESUME_DIRECTORY = (Resolve-Path -LiteralPath $configuredDirectory).Path
            }
        }
        catch {
            # Matching remains unavailable while All Discoveries can still start.
        }
    }
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($dsnPointer)
    $dsnPointer = [IntPtr]::Zero
    $secureDsn.Dispose()
    $secureDsn = $null

    Push-Location -LiteralPath $code
    $locationPushed = $true
    # The credential is inherited in memory, not shell history, logs or argv.
    & $python -E -s -m src.web.mobile_server
    $exitCode = $LASTEXITCODE
}
catch {
    # Do not relay PowerShell's exception text; platform messages may contain paths.
    [Console]::Error.WriteLine('Could not start the private mobile receiver. Verify the current Windows account, settings, and existing dashboard credential.')
}
finally {
    if ($locationPushed) { Pop-Location }
    if ($dsnPointer -ne [IntPtr]::Zero) { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($dsnPointer) }
    if ($null -ne $secureDsn) { $secureDsn.Dispose() }
    foreach ($name in $envBefore.Keys) {
        [Environment]::SetEnvironmentVariable($name, $envBefore[$name], 'Process')
    }
}
exit $exitCode
