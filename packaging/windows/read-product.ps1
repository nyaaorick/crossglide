param([string]$Exe, [string]$Msi, [switch]$VerifyPublisher)
$ErrorActionPreference = 'Stop'

function Read-MsiValue($database, $query) {
    $view = $database.OpenView($query)
    try {
        [void]$view.Execute()
        $record = $view.Fetch()
        if (!$record) { throw "Missing MSI record for $query" }
        $record.StringData(1)
    } finally {
        [void]$view.Close()
    }
}

if ($VerifyPublisher) {
    if ([string]::IsNullOrWhiteSpace($env:SIGNPATH_PUBLISHER)) { throw 'Expected publisher is required' }
    foreach ($file in @($Exe, $Msi)) {
        if (!$file) { continue }
        $sig = Get-AuthenticodeSignature -LiteralPath $file
        if ($sig.Status -ne 'Valid' -or $sig.SignatureType -ne 'Authenticode' -or
            $sig.SignerCertificate.Subject -cne $env:SIGNPATH_PUBLISHER) {
            throw "Expected a valid embedded signature by '$env:SIGNPATH_PUBLISHER' on $file"
        }
    }
}

$properties = @{}
if ($Exe) {
    $info = [Diagnostics.FileVersionInfo]::GetVersionInfo($Exe)
    $properties.exe_name = $info.ProductName
    $properties.exe_version = $info.ProductVersion
    $properties.exe_numeric_version = ($info.ProductMajorPart, $info.ProductMinorPart, $info.ProductBuildPart, $info.ProductPrivatePart) -join '.'
}
if ($Msi) {
    $installer = New-Object -ComObject WindowsInstaller.Installer
    $db = $installer.OpenDatabase($Msi, 0)
    $properties.msi_name = Read-MsiValue $db "SELECT ``Value`` FROM ``Property`` WHERE ``Property`` = 'ProductName'"
    $properties.msi_version = Read-MsiValue $db "SELECT ``Value`` FROM ``Property`` WHERE ``Property`` = 'ProductVersion'"
    $properties.tray_file_version = Read-MsiValue $db "SELECT ``Version`` FROM ``File`` WHERE ``File`` = 'TrayExe'"
}
$properties | ConvertTo-Json -Compress
