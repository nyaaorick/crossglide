# 仅在一次性的干净 Windows 运行器执行，驱动步骤需要管理员权限。
$ErrorActionPreference = 'Stop'
$manifestFiles = @(Get-ChildItem target/package-windows/*.json)
if ($manifestFiles.Count -ne 1) { throw '需要一个待验证的安装包' }
$manifest = Get-Content $manifestFiles[0] -Raw | ConvertFrom-Json
$msi = Join-Path $manifestFiles[0].DirectoryName $manifest.file
$hash = (Get-FileHash $msi).Hash.ToLowerInvariant()
$checksum = (Get-Content "$msi.sha256" -Raw).TrimEnd()
if ($manifest.sha256 -cne $hash -or $checksum -cne "$hash  $($manifest.file)") {
    throw '安装包校验失败'
}
$exe = "$env:LOCALAPPDATA\Crossglide\crossglide.exe"
$link = Join-Path ([Environment]::GetFolderPath('Programs')) 'Crossglide.lnk'
$config = "$env:APPDATA\crossglide\agent.toml"
$installer = New-Object -ComObject WindowsInstaller.Installer
$upgradeCode = ([guid]$manifest.upgrade_code).ToString('B').ToUpperInvariant()
$runKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
$marker = 'HKCU:\Software\Crossglide\Installer'
function LoginCommand {
    (Get-ItemProperty $runKey -ErrorAction SilentlyContinue).Crossglide
}
function CheckSignature($file) {
    $sig = Get-AuthenticodeSignature $file
    if ($sig.Status -ne 'Valid' -or $sig.SignerCertificate.Thumbprint -ne $env:CROSSGLIDE_SIGN_THUMBPRINT) {
        throw "签名验证失败：$file"
    }
}
function Read-MsiValue($database, $query) {
    $view = $database.OpenView($query)
    try {
        $view.Execute()
        $record = $view.Fetch()
        if (!$record) { throw "Missing MSI record for $query" }
        $record.StringData(1)
    } finally {
        $view.Close()
    }
}
function CheckProductIdentity {
    $db = $installer.OpenDatabase($msi, 0)
    $info = [Diagnostics.FileVersionInfo]::GetVersionInfo($exe)
    $properties = @{
        msi_name = Read-MsiValue $db "SELECT ``Value`` FROM ``Property`` WHERE ``Property`` = 'ProductName'"
        msi_version = Read-MsiValue $db "SELECT ``Value`` FROM ``Property`` WHERE ``Property`` = 'ProductVersion'"
        tray_file_version = Read-MsiValue $db "SELECT ``Version`` FROM ``File`` WHERE ``File`` = 'TrayExe'"
        exe_name = $info.ProductName
        exe_version = $info.ProductVersion
        exe_numeric_version = ($info.ProductMajorPart, $info.ProductMinorPart, $info.ProductBuildPart, $info.ProductPrivatePart) -join '.'
    }
    $properties | ConvertTo-Json | python -B packaging/windows/verify_identity.py ($manifestFiles[0].FullName) $msi $exe
    if ($LASTEXITCODE) { throw 'Windows release product identity verification failed' }
}
function Invoke-Msi($operation, $file) {
    $log = Join-Path $env:TEMP "crossglide-msi.log"
    $process = Start-Process msiexec.exe -ArgumentList "$operation `"$file`" /qn /norestart /l*v `"$log`"" -Wait -PassThru
    if ($process.ExitCode -ne 0) {
        Get-Content $log -Tail 100
        throw "msiexec $operation 失败：$($process.ExitCode)"
    }
}
if ((Test-Path $exe) -or (Test-Path $link) -or (Test-Path $marker) -or
    (Test-Path $config) -or ($null -ne (LoginCommand))) { throw '运行器已有安装或用户配置' }
CheckSignature $msi
Invoke-Msi /i $msi
CheckSignature $exe
CheckProductIdentity
if ((LoginCommand) -or (Get-ItemPropertyValue $marker Executable) -ne $exe) {
    throw '首次安装的登录设置或程序路径不正确'
}
$shell = New-Object -ComObject WScript.Shell
if (!(Test-Path $link) -or $shell.CreateShortcut($link).TargetPath -ne $exe) {
    throw '开始菜单快捷方式目标不正确'
}
function Wait-For($condition, $message) {
    $deadline = (Get-Date).AddSeconds(30)
    while (!(& $condition)) {
        if ((Get-Date) -ge $deadline) { throw $message }
        Start-Sleep -Milliseconds 250
    }
}
function Start-Tray {
    Start-Process $link
    Wait-For { Get-Process crossglide -ErrorAction SilentlyContinue | Where-Object Path -eq $exe } '开始菜单未启动安装版'
    Get-Process crossglide | Where-Object Path -eq $exe
}
$log = Join-Path (Split-Path $config) 'agent.log'
$tray = Start-Tray
try {
    Wait-For { Test-Path $config } '安装版未生成用户配置'
    # Exercise the original installed icon before killing the setup process.
    foreach ($enabled in @($true, $false)) {
        $transition = if ($enabled) { 'enable' } else { 'disable' }
        try {
            python packaging/windows/toggle-login.py $tray.Id
            if ($LASTEXITCODE) { throw "Installed tray menu failed to $transition Start at login" }
            Wait-For {
                if ($enabled) { (LoginCommand) -ceq "`"$exe`"" }
                else { $null -eq (LoginCommand) }
            } "Unexpected Run value after selecting Start at login to $transition it"
            if ($enabled) { Write-Host "Start at login enabled. Verified Run value $(LoginCommand)" }
            else { Write-Host 'Start at login disabled. Verified Run value absent.' }
        } catch {
            Write-Host "Installed PID $($tray.Id), transition $transition, Run value '$(LoginCommand)'"
            Get-Content -LiteralPath $log -ErrorAction SilentlyContinue
            throw
        }
    }
} finally {
    $tray.Kill()
    $tray.WaitForExit()
}

# 两个独立身份互相固定指纹；托盘继续从安装版的默认配置目录读取设置。
$agent = Resolve-Path 'target/x86_64-pc-windows-msvc/release/crossglide-agent.exe'
$peerDir = Join-Path $env:TEMP 'crossglide-peer'
$peerPin = & $agent --config-dir $peerDir fingerprint
if ($LASTEXITCODE) { throw '无法生成对端身份' }
$trayPin = & $agent fingerprint
if ($LASTEXITCODE) { throw '无法读取安装版身份' }
$socket = [Net.Sockets.UdpClient]::new(0)
$port = $socket.Client.LocalEndPoint.Port
$socket.Dispose()
@"
role = "listen"
port = $port
peer_fingerprint = "$trayPin"
[touch]
enabled = false
"@ | Set-Content "$peerDir\agent.toml" -Encoding utf8NoBOM
@"
role = "connect"
port = $port
server = "127.0.0.1"
peer_fingerprint = "$peerPin"
[touch]
enabled = false
"@ | Set-Content $config -Encoding utf8NoBOM
$configHash = (Get-FileHash $config).Hash
$peer = Start-Process $agent -ArgumentList "--config-dir `"$peerDir`" run" -PassThru
try {
    $tray = Start-Tray
    Wait-For {
        if ($peer.HasExited -or $tray.HasExited) { throw '配对进程提前退出' }
        Select-String -Path $log -Pattern "connected to .* at .*:${port}; max datagram" -Quiet
    } '安装版未与配对端完成握手'

    try {
        $helper = Start-Process $exe -Verb RunAs -ArgumentList '--install-driver' -PassThru
        if (!$helper.WaitForExit(120000)) { throw '驱动安装入口超过 120 秒仍未退出' }
        if ($helper.ExitCode -ne 0) { throw "驱动安装入口退出码：$($helper.ExitCode)" }
    } catch {
        Get-Content $log -Tail 80 -ErrorAction SilentlyContinue
        Get-Content "$env:SystemRoot\inf\setupapi.dev.log" -Tail 80 -ErrorAction SilentlyContinue
        throw
    }
    $driverDir = "$env:ProgramFiles\Crossglide\driver"
    signtool verify /pa /c "$driverDir\crossglide-touchpad.cat" "$driverDir\crossglide-touchpad.inf"
    if ($LASTEXITCODE) { throw '解包的 INF 与已签名的驱动编录不匹配' }
    foreach ($source in Get-ChildItem drivers/touchpad/package) {
        $installed = Join-Path $driverDir $source.Name
        if ((Get-FileHash $installed).Hash -ne (Get-FileHash $source.FullName).Hash) {
            throw "内嵌驱动文件不符：$installed"
        }
    }
} finally {
    if (!$peer.HasExited) {
        $peer.Kill()
        $peer.WaitForExit()
    }
    if ($tray -and !$tray.HasExited) {
        $tray.Kill()
        $tray.WaitForExit()
    }
}
Invoke-Msi /x $msi

# 用相同组件和 UpgradeCode 创建较低版本的夹具，再通过实际产物升级。
$fixture = Join-Path $env:TEMP 'crossglide-upgrade'
New-Item $fixture -ItemType Directory | Out-Null
Copy-Item target/x86_64-pc-windows-msvc/release/crossglide.exe $fixture
$previous = Join-Path $fixture 'previous.msi'
wix build -arch x64 -d Version=0.0.0 -d "Stage=$fixture" -intermediateFolder "$fixture\obj" -o $previous packaging/windows/Crossglide.wxs
if ($LASTEXITCODE) { exit $LASTEXITCODE }
Invoke-Msi /i $previous
# 模拟用户已开启登录启动。升级应把旧命令改为受 MSI 管理的带引号路径。
Set-ItemProperty $runKey Crossglide '"C:\旧目录\crossglide.exe"'
Invoke-Msi /i $msi
CheckSignature $exe
CheckProductIdentity
$products = @($installer.RelatedProducts($upgradeCode))
if ($products.Count -ne 1 -or $installer.ProductInfo($products[0], 'VersionString') -ne $manifest.version) {
    throw '升级后注册的 MSI 产品数量或版本不正确'
}
if ((LoginCommand) -ne "`"$exe`"" -or (Get-FileHash $config).Hash -ne $configHash) {
    throw '升级后登录路径或用户配置不正确'
}
Invoke-Msi /x $msi
if (@($installer.RelatedProducts($upgradeCode)).Count -or
    (Test-Path $exe) -or (Test-Path $link) -or ($null -ne (LoginCommand)) -or
    (Get-ItemProperty $marker -ErrorAction SilentlyContinue).Executable -or
    (Get-FileHash $config).Hash -ne $configHash) { throw '卸载后的文件、登录项或配置不正确' }
