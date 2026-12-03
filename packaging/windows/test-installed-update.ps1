# Run through test_installed_update.py to use the release workflow's actual manifest.
param([Parameter(Mandatory)][string]$ReleaseDirectory)
$ErrorActionPreference = 'Stop'

function Assert-True($condition, [string]$message) {
    if (!$condition) { throw $message }
}

function Assert-Rejected([scriptblock]$command, [string]$description) {
    try {
        & $command | Out-Null
    } catch {
        return
    }
    throw "Accepted $description"
}

$manifestFile = Join-Path $ReleaseDirectory 'updater-assets.json'
$json = Get-Content -LiteralPath $manifestFile -Raw
$release = $json | ConvertFrom-Json
$releaseVersion = $release.version
$baseline = '0.1.4'
$windows = @($release.assets | Where-Object platform -eq windows)[0]
$msi = Join-Path $ReleaseDirectory $windows.file
$msiText = [IO.File]::ReadAllText($msi)
$oldMsi = Join-Path $ReleaseDirectory 'baseline.msi'
[IO.File]::WriteAllText($oldMsi, 'installed baseline fixture')
$env:LOCALAPPDATA = Join-Path $ReleaseDirectory 'local app data'
New-Item -ItemType Directory -Path $env:LOCALAPPDATA | Out-Null

. (Join-Path $PSScriptRoot 'installed-update.ps1')
$TestThumbprint = 'a' * 40
$testPin = $TestThumbprint
$approvedSubject = 'CN=SignPath Foundation, O=SignPath Foundation'
$Publisher = ''
$originalLogin = @{ text = '"%LOCALAPPDATA%\Crossglide\crossglide.exe"'; kind = 'ExpandString' }

# Supply Windows observations at their native boundaries. Selection, trust, digest,
# staging, locks, journal, activation and recovery all use the installed helper.
function Get-CimInstance($ClassName, $Filter) {
    if ($ClassName -eq 'Win32_Processor') { return @{ Architecture = 9 } }
    if ($ClassName -ne 'Win32_Process') { throw "Unexpected CIM query $ClassName" }
    $script:waited = $true
}

function Get-AuthenticodeSignature($LiteralPath) {
    $status = 'Valid'
    $pin = $testPin
    $subject = $approvedSubject
    if ([IO.File]::ReadAllText($LiteralPath) -ceq $msiText) {
        $status = $script:signatureStatus
        $pin = $script:signerPin
        $subject = $script:signerSubject
    }
    @{ Status = $status; SignatureType = $script:signatureType
       SignerCertificate = @{ Subject = $subject; Thumbprint = $pin } }
}

function Get-MsiIdentity($path) {
    $bytes = [IO.File]::ReadAllText($path)
    if ($bytes -ceq $msiText) { $v = $releaseVersion }
    elseif ($bytes -ceq 'installed baseline fixture') { $v = $baseline }
    else { throw 'Unknown fixture package' }
    $id = @{ name = 'Crossglide'; version = $v; platform = 'x64'; product = "product-$v"
             upgrade = '{A8132CED-9A3B-417D-8A2D-7F701079F952}'; package = "package-$v"; trayVersion = "$v.0" }
    if ($v -ceq $releaseVersion -and $script:badField) { $id[$script:badField] = 'mismatch' }
    $id
}
function Get-Registration {
    if ($script:installed) {
        @{ version = $script:installed; product = "product-$script:installed"; package = "package-$script:installed" }
    }
}
function Assert-Installed($version) {
    Assert-True ($script:installed -ceq $version) "Installed $script:installed, expected $version"
}
function Get-Login { $script:login }
function Set-Login($value) { $script:login = $value }
function Invoke-Msi($operation, $path) {
    Assert-True $script:waited 'Transaction changed an active installation'
    if ($operation -ceq '/x') {
        Assert-True ($path -ceq "product-$script:installed") 'Uninstalled an unrelated product'
        $script:installed = $null
        $script:login = $null
    } elseif ($operation -ceq '/i') {
        $script:installed = (Get-MsiIdentity $path).version
        if ($script:login -and $script:login.text) { $script:login = @{text = '"' + $exe + '"'; kind = 'String'} }
    } else { throw "Unexpected MSI operation $operation" }
    $script:msiCalls.Add("$operation $script:installed")
}
function Start-Installed($version) {
    Assert-Installed $version
    $script:starts.Add($version)
    if ($version -eq $releaseVersion -and $script:failedAgent) { throw 'Agent readiness timed out' }
    if ($version -eq $baseline -and $script:failedRecovery) { throw 'Recovery interrupted' }
}
function Reset-Install {
    if (Test-Path $testCache) { Remove-Item -Recurse -LiteralPath $testCache }
    $script:installed = $baseline
    $script:InstalledVersion = $baseline
    $script:InstalledMsi = $oldMsi
    $script:Manifest = $manifestFile
    $script:login = $originalLogin
    $script:waited = $false
    $script:msiCalls = [Collections.Generic.List[string]]::new()
    $script:starts = [Collections.Generic.List[string]]::new()
    $script:signatureStatus = 'Valid'
    $script:signatureType = 'Authenticode'
    $script:signerPin = $testPin
    $script:signerSubject = $approvedSubject
    $script:failedAgent = $false
    $script:failedRecovery = $false
    $script:badField = ''
}
function Stage {
    $Operation = 'Prepare'
    Assert-True ((Invoke-InstalledUpdate) -eq 10) 'Expected a staged update'
    Assert-True ($script:msiCalls.Count -eq 0) 'Preparation changed the running installation'
}
function Act($Operation) { Invoke-InstalledUpdate }

$testCache = Join-Path $env:LOCALAPPDATA 'CrossglideUpdateTest'
$journalFile = Join-Path $testCache 'state.json'
Reset-Install

# The real release selector must also bind the platform, target, architecture and filename.
Assert-True ((Select-UpdateAsset $release $baseline $true).file -ceq $windows.file) 'Wrong Windows release asset'
Assert-Rejected { Select-UpdateAsset $release $baseline $false } 'a fixture on the production channel'
foreach ($field in 'platform', 'target', 'architecture', 'file', 'sha256') {
    $changed = $json | ConvertFrom-Json
    @($changed.assets | Where-Object platform -eq windows)[0].$field = 'unexpected'
    Assert-Rejected { Select-UpdateAsset $changed $baseline $true } "bad manifest $field"
}
foreach ($v in '0.1.8-beta.1', '1.0', '01.0.7', '256.0.0', '0.1.65536') {
    $changed = $json | ConvertFrom-Json
    $changed.version = $v
    Assert-Rejected { Select-UpdateAsset $changed $baseline $true } "version $v"
}
$changed = $json | ConvertFrom-Json
$changed.assets += $windows
Assert-Rejected { Select-UpdateAsset $changed $baseline $true } 'ambiguous Windows assets'
Assert-True ($null -eq (Select-UpdateAsset $release '255.0.0' $true)) 'Offered a downgrade'

# Keep certificate chain and signer observations distinct. Exercise both publisher policies.
$TestThumbprint = ''
$Publisher = $approvedSubject
Assert-Signature $msi
$script:signerSubject = 'CN=Crossglide Runner'
Assert-Rejected { Assert-Signature $msi } 'a trusted signature by a different publisher'
$Publisher = ''
$TestThumbprint = $testPin
$script:signerPin = 'b' * 40
Assert-Rejected { Assert-Signature $msi } 'a different fixture certificate'
$script:signerPin = $testPin
$script:signatureType = 'Catalog'
Assert-Rejected { Assert-Signature $msi } 'a catalog signature'

foreach ($field in 'name', 'version', 'platform', 'upgrade', 'trayVersion') {
    Reset-Install
    $script:badField = $field
    Assert-Rejected { Act Prepare } "bad MSI $field"
    Assert-True ($script:msiCalls.Count -eq 0) "Installed MSI with bad $field"
    Start-Installed $baseline
}
Reset-Install
$Manifest = Join-Path $ReleaseDirectory 'unavailable.json'
Assert-Rejected { Act Prepare } 'offline metadata'
Start-Installed $baseline
Reset-Install
[IO.File]::WriteAllText($msi, 'partial')
try { Assert-Rejected { Act Prepare } 'a truncated MSI' }
finally { [IO.File]::WriteAllText($msi, $msiText) }
Assert-True (!(Test-Path $journalFile)) 'Staged a partial download'
Start-Installed $baseline

foreach ($fault in 'untrusted', 'wrong signer', 'wrong rollback source') {
    Reset-Install
    switch ($fault) {
        'untrusted' { $script:signatureStatus = 'NotTrusted' }
        'wrong signer' { $script:signerPin = 'b' * 40 }
        'wrong rollback source' { $InstalledMsi = $msi }
    }
    Assert-Rejected { Act Prepare } "preparation with $fault"
    Assert-True (!(Test-Path $journalFile)) "Staged MSI with $fault"
    Start-Installed $baseline
}
Reset-Install
Stage
$prepared = [IO.File]::ReadAllText($journalFile)
$script:signerPin = 'b' * 40
Assert-Rejected { Act Prepare } 'replacement of a valid staged update by a package signed with another key'
Assert-True ($prepared -ceq [IO.File]::ReadAllText($journalFile)) 'Lost the previously prepared update'

# With a staged MSI, a busy tray cancels preflight by closing its input.
Reset-Install
Stage
$inputBackup = [Console]::In
try {
    [Console]::SetIn([IO.StringReader]::new(''))
    Assert-True ((Act CommitFromTray) -eq 0) 'Could not cancel idle commit'
    Assert-True (!$script:waited -and !$script:msiCalls.Count) 'Cancellation changed the installation'
    [Console]::SetIn([IO.StringReader]::new("apply`n"))
    Assert-True ((Act CommitFromTray) -eq 0) 'Idle commit failed'
    Assert-True ($script:starts[0] -eq $releaseVersion) 'Idle commit failed to restart the tray'
} finally { [Console]::SetIn($inputBackup) }

foreach ($fault in 'signature', 'publisher', 'architecture', 'digest') {
    Reset-Install
    Stage
    switch ($fault) {
        'signature' { $script:signatureStatus = 'HashMismatch' }
        'publisher' { $script:signerPin = 'b' * 40 }
        'architecture' { $script:badField = 'platform' }
        'digest' { [IO.File]::AppendAllText((Join-Path $testCache ($windows.sha256 + '.msi')), 'modified') }
    }
    Assert-Rejected { Act Commit } "post-prepare $fault change"
    Assert-True ($script:msiCalls.Count -eq 0) "Commit changed the installation on $fault failure"
    Assert-True (($script:starts -join ',') -ceq $baseline) 'Commit rejection did not restart the working app'
}
foreach ($enabled in $true, $false) {
    Reset-Install
    if (!$enabled) { $script:login = $null }
    Stage
    Assert-True ((Act Commit) -eq 0) 'Commit failed'
    Assert-True (($script:msiCalls -join ',') -ceq "/i $releaseVersion") 'Expected an in-place upgrade'
    Assert-True (($script:starts -join ',') -ceq $releaseVersion) 'Candidate did not start'
    if ($enabled) {
        $stable = Join-Path $env:LOCALAPPDATA 'Crossglide\crossglide.exe'
        Assert-True ($script:login.text -ceq ('"' + $stable + '"')) 'Login entry was not migrated'
    } else { Assert-True ($null -eq $script:login) 'Enabled a previously disabled login entry' }
    $InstalledVersion = $releaseVersion
    Assert-True ((Act Prepare) -eq 0) 'Should report no update after successful restart'
}

foreach ($interrupt in $false, $true) {
    Reset-Install
    Stage
    $script:failedAgent = $true
    $script:failedRecovery = $interrupt
    Assert-Rejected { Act Commit } 'a candidate whose agent failed'
    if ($interrupt) {
        Assert-True (((Get-Content -LiteralPath $journalFile -Raw | ConvertFrom-Json).phase) -ceq 'pending') 'Lost pending transaction'
        Assert-Rejected { Act Prepare } 'preparation over an interrupted transaction'
        $script:failedRecovery = $false
        Assert-True ((Act Recover) -eq 0) 'Recovery retry failed'
    }
    Assert-True (($script:msiCalls -join ',') -ceq "/i $releaseVersion,/x ,/i $baseline") 'Working MSI was not reinstalled'
    Assert-True ($script:starts[0] -ceq $releaseVersion -and $script:starts[-1] -ceq $baseline) 'Working app was not relaunched'
    Assert-True ($script:login.text -ceq $originalLogin.text -and $script:login.kind -ceq $originalLogin.kind) 'Login command not restored'
    $record = Get-Content -LiteralPath $journalFile -Raw | ConvertFrom-Json
    Assert-True ($record.phase -ceq 'current' -and $record.current.version -ceq $baseline) 'Rollback journal is incomplete'
}

# The approved public subject can be the Foundation's. Serve both release URLs
# from the local handoff while exercising the production channel and cache.
Reset-Install
$TestThumbprint = ''
$Publisher = $approvedSubject
$InstalledMsi = ''
$Manifest = 'https://github.com/nyaaorick/crossglide/releases/latest/download/updater-assets.json'
$publicRelease = $json | ConvertFrom-Json
$publicRelease.distribution = 'candidate'
function Invoke-WebRequest([switch]$UseBasicParsing, $Uri, $OutFile, $TimeoutSec) {
    $download = 'https://github.com/nyaaorick/crossglide/releases/download'
    switch -CaseSensitive ($Uri) {
        $Manifest { [IO.File]::WriteAllText($OutFile, ($publicRelease | ConvertTo-Json -Depth 8)) }
        "$download/v$releaseVersion/$($windows.file)" { [IO.File]::Copy($msi, $OutFile) }
        "$download/v$baseline/Crossglide-$baseline-windows-x86_64.msi" { [IO.File]::Copy($oldMsi, $OutFile) }
        default { throw "Unexpected release URL $Uri" }
    }
}
Stage
$script:signerSubject = 'CN=Other approved Windows publisher'
Assert-Rejected { Act Commit } 'a different public publisher at commit'
Assert-True ($script:msiCalls.Count -eq 0) 'Changed the working installation after signer rejection'
$script:signerSubject = $approvedSubject
Assert-True ((Act Commit) -eq 0) 'Public upgrade did not commit'
$cache = Join-Path $env:LOCALAPPDATA 'CrossglideUpdate'
Assert-True (@(Get-ChildItem -LiteralPath $cache -Filter '*.msi').Count -eq 1) 'Retained unreferenced installers'
