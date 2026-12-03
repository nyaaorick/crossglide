# This helper runs outside the MSI install directory so Windows Installer can replace the tray.
param(
    [ValidateSet('Prepare', 'Commit', 'CommitFromTray', 'Recover')][string]$Operation,
    [string]$Manifest, [string]$InstalledMsi, [string]$InstalledVersion,
    [string]$Publisher, [string]$TestThumbprint
)

$ErrorActionPreference = 'Stop'

function ConvertTo-StableVersion([string]$text) {
    if ($text -cnotmatch '\A(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}\z') {
        throw "Expected a stable MSI version, found '$text'"
    }
    $v = [version]$text
    if ($v.Major -gt 255 -or $v.Minor -gt 255 -or $v.Build -gt 65535) {
        throw "Version exceeds MSI limits: $text"
    }
    $v
}

function Select-UpdateAsset($release, $currentVersion, [bool]$fixture) {
    $distribution = if ($fixture) { 'fixture' } else { 'candidate' }
    if ($release.version -isnot [string] -or $release.commit -isnot [string] -or
        $release.repository -isnot [string] -or $release.distribution -isnot [string] -or
        $release.repository -cne 'nyaaorick/crossglide' -or
        $release.distribution -cne $distribution -or $release.commit -cnotmatch '\A[0-9a-f]{40}\z') {
        throw 'Unexpected release source or distribution channel'
    }
    $v = ConvertTo-StableVersion $release.version
    $assets = @($release.assets | Where-Object {
        $_.platform -is [string] -and $_.target -is [string] -and $_.architecture -is [string] -and
        $_.platform -ceq 'windows' -and
        $_.target -ceq 'x86_64-pc-windows-msvc' -and $_.architecture -ceq 'x86_64' })
    if ($assets.Count -ne 1 -or $assets[0].file -isnot [string] -or $assets[0].sha256 -isnot [string] -or
        $assets[0].file -cne "Crossglide-$v-windows-x86_64.msi" -or
        $assets[0].sha256 -cnotmatch '\A[0-9a-f]{64}\z') {
        throw 'Expected a single Windows x64 MSI release asset'
    }
    if ($v -gt (ConvertTo-StableVersion $currentVersion)) { $assets[0] }
}

function Assert-Host {
    $processors = @(Get-CimInstance Win32_Processor)
    if (![Environment]::Is64BitProcess -or !$processors.Count -or
        @($processors | Where-Object Architecture -ne 9).Count) {
        throw 'The installed updater requires native x64 Windows'
    }
}

function Assert-Signature($path) {
    $sig = Get-AuthenticodeSignature -LiteralPath $path
    if ($sig.Status -ne 'Valid' -or $sig.SignatureType -ne 'Authenticode') {
        throw "Invalid embedded signature on $path"
    }
    if ($TestThumbprint) {
        if ($sig.SignerCertificate.Thumbprint -ne $TestThumbprint) {
            throw "Unexpected fixture signer on $path"
        }
    } elseif (!$Publisher -or $sig.SignerCertificate.Subject -cne $Publisher) {
        throw "Unexpected release publisher on $path"
    }
}

function Get-Registration {
    $installer = New-Object -ComObject WindowsInstaller.Installer
    $products = @($installer.RelatedProducts($upgradeCode))
    if (!$products.Count) { return }
    if ($products.Count -ne 1 -or $installer.ProductInfo($products[0], 'AssignmentType') -ne '0') {
        throw 'Expected a single per-user Crossglide installation'
    }
    @{ version = $installer.ProductInfo($products[0], 'VersionString')
       product = $products[0]; package = $installer.ProductInfo($products[0], 'PackageCode') }
}

function Assert-Installed($version) {
    $registration = Get-Registration
    if ($registration.version -cne $version -or
        (Get-ItemPropertyValue 'HKCU:\Software\Crossglide\Installer' Executable) -ne $exe) {
        throw 'The installed version and stable installation path must match the MSI registration'
    }
    Assert-Signature $exe
    $info = [Diagnostics.FileVersionInfo]::GetVersionInfo($exe)
    if ($info.ProductName -cne 'Crossglide' -or $info.ProductVersion -cne $version) {
        throw "Unexpected installed executable at $exe"
    }
}

function Read-MsiValue($db, $query) {
    $view = $db.OpenView($query)
    try {
        [void]$view.Execute()
        $record = $view.Fetch()
        if (!$record) { throw "Missing MSI field: $query" }
        $record.StringData(1)
    } finally {
        [void]$view.Close()
        if ($record) { [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($record) }
        [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($view)
    }
}

function Get-MsiIdentity($path) {
    $installer = New-Object -ComObject WindowsInstaller.Installer
    $db = $installer.OpenDatabase($path, 0)
    try {
        $summary = $db.SummaryInformation(0)
        $properties = @{}
        foreach ($key in 'ProductName', 'ProductVersion', 'ProductCode', 'UpgradeCode') {
            $properties[$key] = Read-MsiValue $db "SELECT ``Value`` FROM ``Property`` WHERE ``Property``='$key'"
        }
        @{ name = $properties.ProductName; version = $properties.ProductVersion
           product = $properties.ProductCode; upgrade = $properties.UpgradeCode
           platform = ($summary.Property(7) -split ';')[0]; package = $summary.Property(9)
           trayVersion = Read-MsiValue $db "SELECT ``Version`` FROM ``File`` WHERE ``File``='TrayExe'" }
    } finally {
        if ($summary) { [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($summary) }
        [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($db)
        [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($installer)
    }
}

function Assert-Package($path, $version, $registration) {
    Assert-Signature $path
    $id = Get-MsiIdentity $path
    if ($id.name -cne 'Crossglide' -or $id.version -cne $version -or $id.upgrade -ne $upgradeCode -or
        $id.platform -cne 'x64' -or $id.trayVersion -cne "$version.0") {
        throw "MSI product, target or version mismatch for $path"
    }
    if ($registration -and ($registration.product -ne $id.product -or $registration.package -ne $id.package)) {
        throw 'The rollback MSI must be the package registered for the installed app'
    }
}

function Copy-Source($source, $path) {
    if ($source -match '^https://') {
        Invoke-WebRequest -UseBasicParsing -Uri $source -OutFile $path -TimeoutSec 90
    } elseif ($source -and $source -notmatch '^\w+://') {
        [IO.File]::Copy([IO.Path]::GetFullPath($source), $path, $true)
    } else { throw 'Expected a local file or HTTPS URL' }
}

function Get-PackagePath($record) {
    if ($record.sha256 -cnotmatch '\A[0-9a-f]{64}\z') { throw 'Invalid cached digest' }
    Join-Path $root ($record.sha256 + '.msi')
}

function Save-Package($source, $version, $digest, $registration) {
    $tmp = Join-Path $root ("download-$([guid]::NewGuid()).msi")
    try {
        Copy-Source $source $tmp
        $hash = (Get-FileHash -LiteralPath $tmp -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($digest -and $digest -cne $hash) { throw 'Downloaded MSI digest mismatch' }
        Assert-Package $tmp $version $registration
        $record = @{ version = $version; sha256 = $hash }
        $path = Get-PackagePath $record
        if ([IO.File]::Exists($path)) { [IO.File]::Replace($tmp, $path, [System.Management.Automation.Language.NullString]::Value) }
        else { [IO.File]::Move($tmp, $path) }
        $record
    } finally { [IO.File]::Delete($tmp) }
}

function Open-Package($record, $registration) {
    $path = Get-PackagePath $record
    # Keep these exact bytes read-only through both verification and msiexec.
    $handle = [IO.File]::Open($path, 'Open', 'Read', 'Read')
    try {
        if ((Get-FileHash -InputStream $handle -Algorithm SHA256).Hash -ne $record.sha256) {
            throw 'Retained MSI digest mismatch'
        }
        Assert-Package $path $record.version $registration
        return $handle
    } catch { $handle.Dispose(); throw }
}

function Save-State($state) {
    $tmp = Join-Path $root ("state-$([guid]::NewGuid()).tmp")
    try {
        $bytes = [Text.Encoding]::UTF8.GetBytes(($state | ConvertTo-Json -Depth 8))
        $f = [IO.File]::Open($tmp, 'CreateNew', 'Write', 'None')
        try { $f.Write($bytes, 0, $bytes.Length); $f.Flush($true) } finally { $f.Dispose() }
        if ([IO.File]::Exists($journal)) { [IO.File]::Replace($tmp, $journal, [System.Management.Automation.Language.NullString]::Value) }
        else { [IO.File]::Move($tmp, $journal) }
    } finally { [IO.File]::Delete($tmp) }
}

function Remove-UnusedPackages {
    # Read the durable journal under the transaction lock, even after an operation failed.
    $state = if ([IO.File]::Exists($journal)) { [IO.File]::ReadAllText($journal) | ConvertFrom-Json }
    if ($state -and $state.phase -notin 'current', 'staged', 'pending') { return }
    $keep = @($state.current.sha256, $state.candidate.sha256)
    foreach ($file in [IO.Directory]::EnumerateFiles($root, '*.msi')) {
        $stem = [IO.Path]::GetFileNameWithoutExtension($file)
        if ($stem -cmatch '\A[0-9a-f]{64}\z' -and $stem -notin $keep) { [IO.File]::Delete($file) }
        # A killed download has no journal reference and never reached Windows Installer.
        if ($stem -cmatch '\Adownload-[a-f0-9-]{36}\z') { [IO.File]::Delete($file) }
    }
}

function Wait-InstalledExit {
    do {
        $busy = $false
        foreach ($p in @(Get-CimInstance Win32_Process -Filter "Name='crossglide.exe' OR Name='msiexec.exe'")) {
            if ($p.Name -eq 'msiexec.exe') {
                if ($p.CommandLine -and $p.CommandLine.IndexOf("$root\", [StringComparison]::OrdinalIgnoreCase) -ge 0) {
                    $busy = $true
                }
            } else {
                if (!$p.ExecutablePath) { throw "Cannot identify Crossglide PID $($p.ProcessId)" }
                if ($p.ExecutablePath -eq $exe) { $busy = $true }
            }
        }
        if ($busy) { Start-Sleep -Milliseconds 250 }
    } while ($busy)
}

function Get-Login {
    $key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey($loginKey)
    if (!$key) { return }
    try {
        $text = $key.GetValue('Crossglide', $null, 'DoNotExpandEnvironmentNames')
        if ($null -ne $text) {
            $kind = $key.GetValueKind('Crossglide').ToString()
            if ($kind -notin 'String', 'ExpandString') { throw 'Unexpected login registry type' }
            @{ text = $text; kind = $kind }
        }
    } finally { $key.Dispose() }
}

function Set-Login($login) {
    $key = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey($loginKey)
    try {
        if ($null -eq $login) { $key.DeleteValue('Crossglide', $false) }
        else { $key.SetValue('Crossglide', $login.text, [Microsoft.Win32.RegistryValueKind]$login.kind) }
    } finally { $key.Dispose() }
}

function Invoke-Msi($operation, $path) {
    # The log path also identifies an orphaned rollback msiexec client after helper interruption.
    $flags = "/qn /norestart /l*v `"$root\installer.log`" MSIRESTARTMANAGERCONTROL=DisableShutdown MSIDISABLERMRESTART=1"
    $p = Start-Process "$env:SystemRoot\System32\msiexec.exe" -ArgumentList "$operation `"$path`" $flags" -Wait -PassThru
    if ($p.ExitCode -ne 0) { throw "Windows Installer $operation exited with $($p.ExitCode)" }
}

function Start-Installed($version) {
    Assert-Installed $version
    $ready = Join-Path $root ("ready-$([guid]::NewGuid())")
    $p = Start-Process $exe -WorkingDirectory (Split-Path $exe) -ArgumentList "--preview-ready-file `"$ready`"" -PassThru
    try {
        $timer = [Diagnostics.Stopwatch]::StartNew()
        while ($timer.Elapsed.TotalSeconds -lt 30) {
            if ($p.HasExited) { throw "The installed tray exited during startup ($($p.ExitCode))" }
            if ([IO.File]::Exists($ready)) {
                if ($p.MainModule.FileName -ne $exe -or $p.MainModule.FileVersionInfo.ProductVersion -cne $version) {
                    throw 'Running process differs from the requested installation'
                }
                return
            }
            Start-Sleep -Milliseconds 100
        }
        throw 'The installed tray did not confirm agent startup'
    } catch {
        if (!$p.HasExited) { $p.Kill() }
        $p.WaitForExit()
        throw
    } finally { $p.Dispose(); [IO.File]::Delete($ready) }
}

function Prepare-Update($state) {
    Assert-Installed $InstalledVersion
    $metadata = Join-Path $root ("release-$([guid]::NewGuid()).json")
    try {
        Copy-Source $Manifest $metadata
        $release = [IO.File]::ReadAllText($metadata) | ConvertFrom-Json
    } finally { [IO.File]::Delete($metadata) }
    $asset = Select-UpdateAsset $release $InstalledVersion ([bool]$TestThumbprint)
    if (!$asset) { return 0 }

    $registration = Get-Registration
    if ($InstalledMsi) {
        $current = Save-Package $InstalledMsi $InstalledVersion $null $registration
    } elseif ($state.current.version -ceq $InstalledVersion) {
        $current = $state.current
        (Open-Package $current $registration).Dispose()
    } elseif (!$TestThumbprint) {
        $original = "https://github.com/nyaaorick/crossglide/releases/download/v$InstalledVersion/Crossglide-$InstalledVersion-windows-x86_64.msi"
        $current = Save-Package $original $InstalledVersion $null $registration
    } else { throw 'Prepare requires the original signed fixture MSI for recovery' }

    $latest = 'https://github.com/nyaaorick/crossglide/releases/latest/download/updater-assets.json'
    $source = if ($Manifest -ceq $latest) {
                  "https://github.com/nyaaorick/crossglide/releases/download/v$($release.version)/$($asset.file)"
              } elseif ($Manifest -match '^https://') { [Uri]::new([Uri]$Manifest, $asset.file).AbsoluteUri }
              else { Join-Path (Split-Path ([IO.Path]::GetFullPath($Manifest))) $asset.file }
    $candidate = Save-Package $source $release.version $asset.sha256 $null
    Assert-Installed $InstalledVersion
    Save-State @{ phase = 'staged'; current = $current; candidate = $candidate }
    return 10
}

function Restore-Update($state) {
    $old = $state.current
    $registration = Get-Registration
    $oldRegistration = if ($registration.version -ceq $old.version) { $registration }
    $working = Open-Package $old $oldRegistration
    try {
        if ($registration -and !$oldRegistration) {
            if ($registration.version -cne $state.candidate.version) { throw 'Unexpected installed MSI during recovery' }
            # Use the registered ProductCode even when the trial package itself is damaged.
            Invoke-Msi '/x' $registration.product
        }
        if (!$oldRegistration) { Invoke-Msi '/i' $working.Name }
        Set-Login $state.login
        Start-Installed $old.version
        Save-State @{ phase = 'current'; current = $old }
    } finally { $working.Dispose() }
}

function Commit-Update($state) {
    if ($state.phase -cne 'staged' -or $state.current.version -cne $InstalledVersion -or
        (ConvertTo-StableVersion $state.candidate.version) -le (ConvertTo-StableVersion $InstalledVersion)) {
        throw 'Expected a newer staged MSI for the installed app'
    }
    if ($Operation -eq 'CommitFromTray') {
        Assert-Installed $InstalledVersion
        (Open-Package $state.current (Get-Registration)).Dispose()
        (Open-Package $state.candidate $null).Dispose()
        [Console]::Out.WriteLine('ready')
        [Console]::Out.Flush()
        if ([Console]::In.ReadLine() -cne 'apply') { return }
    }
    Wait-InstalledExit
    Assert-Installed $InstalledVersion
    $old = $null
    $candidate = $null
    try {
        try {
            $old = Open-Package $state.current (Get-Registration)
            $candidate = Open-Package $state.candidate $null
            $pending = @{ phase = 'pending'; current = $state.current; candidate = $state.candidate; login = Get-Login }
            Save-State $pending
        } catch {
            # Safe exit has already released the working tray. Resume service on a rejected commit.
            Start-Installed $InstalledVersion
            throw
        }
        try {
            Invoke-Msi '/i' $candidate.Name
            # WiX migrates enabled login entries to the stable path. Preserve a disabled entry.
            if (!$pending.login -or !$pending.login.text) { Set-Login $pending.login }
            Start-Installed $state.candidate.version
        } catch {
            $failure = $_
            Restore-Update $pending
            throw $failure
        }
        Save-State @{ phase = 'current'; current = $state.candidate }
    } finally {
        if ($candidate) { $candidate.Dispose() }
        if ($old) { $old.Dispose() }
    }
}

function Invoke-InstalledUpdate {
    Assert-Host
    if ((!$TestThumbprint -and [string]::IsNullOrWhiteSpace($Publisher)) -or
        ($TestThumbprint -and ($Publisher -or $TestThumbprint -notmatch '\A[0-9a-f]{40}\z'))) {
        throw 'Expected one trusted release publisher or dedicated fixture certificate pin'
    }
    $upgradeCode = '{A8132CED-9A3B-417D-8A2D-7F701079F952}'
    $loginKey = 'Software\Microsoft\Windows\CurrentVersion\Run'
    $exe = Join-Path $env:LOCALAPPDATA 'Crossglide\crossglide.exe'
    $folder = if ($TestThumbprint) { 'CrossglideUpdateTest' } else { 'CrossglideUpdate' }
    $root = Join-Path $env:LOCALAPPDATA $folder
    [void][IO.Directory]::CreateDirectory($root)
    $journal = Join-Path $root 'state.json'
    $lock = [IO.File]::Open((Join-Path $root 'transaction.lock'), 'OpenOrCreate', 'ReadWrite', 'None')
    try {
        $state = if ([IO.File]::Exists($journal)) { [IO.File]::ReadAllText($journal) | ConvertFrom-Json }
        if ($state.phase -ceq 'pending') {
            if ($Operation -ne 'Recover') { throw 'Run recovery for the interrupted MSI transaction' }
            Wait-InstalledExit
            Restore-Update $state
        } elseif ($Operation -eq 'Prepare') {
            return Prepare-Update $state
        } elseif ($Operation -in 'Commit', 'CommitFromTray') {
            Commit-Update $state
        } elseif ($Operation -eq 'Recover') {
            Assert-Installed $InstalledVersion
        } else { throw 'Unknown update operation' }
        return 0
    } finally {
        try { Remove-UnusedPackages } catch { Write-Warning "MSI cache cleanup failed: $_" }
        $lock.Dispose()
    }
}

if ($MyInvocation.InvocationName -ne '.') {
    try { exit (Invoke-InstalledUpdate) }
    catch { [Console]::Error.WriteLine($_); exit 1 }
}
