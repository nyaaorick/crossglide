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
if ((LoginCommand) -or (Get-ItemPropertyValue $marker Executable) -ne $exe) {
    throw '首次安装的登录设置或程序路径不正确'
}
$shell = New-Object -ComObject WScript.Shell
if (!(Test-Path $link) -or $shell.CreateShortcut($link).TargetPath -ne $exe) {
    throw '开始菜单快捷方式目标不正确'
}
Start-Process $link
try {
    $deadline = (Get-Date).AddSeconds(30)
    do {
        Start-Sleep -Milliseconds 500
        $tray = Get-Process crossglide -ErrorAction SilentlyContinue | Where-Object Path -eq $exe
    } until (($tray -and (Test-Path $config)) -or (Get-Date) -gt $deadline)
    if (!$tray -or !(Test-Path $config)) { throw '安装版未启动或未生成用户配置' }
    $configHash = (Get-FileHash $config).Hash

    $helper = Start-Process $exe -Verb RunAs -ArgumentList '--install-driver' -PassThru
    if (!$helper.WaitForExit(120000) -or $helper.ExitCode -ne 0) { throw '驱动安装入口失败' }
    foreach ($source in Get-ChildItem drivers/touchpad/package) {
        $installed = Join-Path "$env:ProgramFiles\Crossglide\driver" $source.Name
        if ((Get-FileHash $installed).Hash -ne (Get-FileHash $source.FullName).Hash) {
            throw "内嵌驱动文件不符：$installed"
        }
    }
} finally {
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
