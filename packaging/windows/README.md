# Windows x86_64 安装包

Crossglide lets a MacBook control a Windows PC and play its system audio. See the [Code signing policy](../../docs/code-signing.md) for release approvals and network behavior.

## 安装和使用

目标系统为 Windows 11 x64。若启动时提示缺少 Visual C++ 运行库，可安装[微软 x64 Redistributable](https://aka.ms/vs/17/release/vc_redist.x64.exe)。

1. 按下方步骤在 Windows 验证环境构建 MSI，在 `target/package-windows/` 中运行 `Get-FileHash .\Crossglide-*.msi -Algorithm SHA256`。核对同目录的 `.sha256` 和 JSON 中的摘要、版本及架构。测试作业的签名证书仅在该运行器受信任。
2. 退出正在运行的托盘程序，双击 MSI，为当前用户安装。开始菜单中的 **Crossglide** 指向 `%LOCALAPPDATA%\Crossglide\crossglide.exe`。打开托盘菜单可以看到「MSI 安装版」或「源码调试」。
3. 在托盘选择 **Open config folder**。首次运行会在 `%APPDATA%\crossglide` 创建配对身份和 `agent.toml`。从两端的 `agent.log` 读取各自指纹，把对端指纹填入各自的 `peer_fingerprint`，再重启托盘程序。
4. **Start at login** 控制当前用户的登录项。全新安装默认关闭；已有登录项在安装或升级时迁移。勾选后运行下方命令，输出应是带引号的安装版路径。**Install touchpad driver** 使用同一程序的 `--install-driver` 入口，经确认和 UAC 提权后安装内嵌驱动。
5. 升级时退出托盘，再运行更高版本的 MSI。卸载时退出托盘，在系统「已安装的应用」中卸载 Crossglide。MSI 移除托盘程序、开始菜单入口和登录项，保留配对身份与设置。已选择安装的设备驱动可按[驱动说明](../../drivers/touchpad/README.md)单独移除。

```powershell
Get-ItemPropertyValue HKCU:\Software\Microsoft\Windows\CurrentVersion\Run Crossglide
```

## 构建和签名

在 Windows x64 上准备 Rust MSVC 工具链、Visual Studio C++ Build Tools、CMake、Python 3、.NET SDK 和 Windows SDK。用 `dotnet tool install --global wix --version 4.0.6` 安装 WiX，把 SDK 的 x64 版 `signtool.exe` 加入 PATH。在仓库根目录运行以下命令。

```powershell
$env:DOTNET_ROLL_FORWARD = 'Major'
$env:CROSSGLIDE_SIGN_THUMBPRINT = '<CurrentUser\My 中代码签名证书的指纹>'
$env:CROSSGLIDE_TIMESTAMP_URL = '<证书提供方的 RFC 3161 时间戳 URL>'
python packaging/windows/package.py
```

The local packager selects a code-signing certificate in the Windows certificate store by thumbprint. The optional RFC 3161 service timestamps the EXE and MSI signatures. For Foundation releases, follow the [protected SignPath configuration and approval commands](../../docs/RELEASING.md). The embedded driver uses its own [driver installation and trust process](../../docs/DESIGN.md#installing-the-driver-from-the-tray).

脚本从 Cargo 读取版本，按锁文件构建 `x86_64-pc-windows-msvc`。现有驱动包支持 AMD64。MSI 使用固定的 UpgradeCode，每次发布递增三段数字版本。脚本先签名托盘程序，再封装、签名并验证 MSI。产物位于 `target/package-windows/`，包含 `Crossglide-<版本>-windows-x86_64.msi`、同名 MSI 的 `.sha256` 和记录版本、架构、Rust 目标、UpgradeCode、文件名与摘要的 JSON。

The Windows packaging workflow supports manual and reusable runs. It test-signs the MSI on a disposable runner and checks Start menu launch, login settings, pairing, driver installation, upgrade and uninstall. The default upload contains the manifest and checksum. For the installed file inventory, candidate approval and prerelease handoff, see the [Windows distribution guide](../../docs/windows-distribution.md).

For an owner-approved build on a personal Windows PC, follow the [personal preview bootstrap, upgrade and recovery commands](../../docs/personal-preview-windows.md).

## Verifying release identity

Install the Rust documentation component with `rustup component add rust-docs` for the standard library copyright notices. Build from a clean checkout. The JSON manifest records the full source commit in `commit`, the signed tray digest in `exe_sha256`, and the signed MSI digest in `sha256`. The packager hashes the signed tray before passing it to WiX.

Dispatch the Windows packaging workflow on the candidate ref. After both a clean install and an upgrade, the workflow checks the MSI's ProductName and ProductVersion and reads the installed tray's PE version resource. Both products must report **Crossglide** and the Cargo version. The fixed PE product version and the MSI file table use a fourth component of zero. The installed tray's SHA-256 must match the signed input. The run summary records the commit, target, version and both digests.

Include this link in the GitHub Release notes so readers can reach the policy from the download page.

```markdown
[Code signing policy](https://github.com/nyaaorick/crossglide/blob/main/docs/code-signing.md)
```
