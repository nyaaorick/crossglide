# macOS 安装与构建

For an owner-approved in-place update of an existing installation, follow the [personal preview instructions](../../docs/personal-preview-macos.md).

## 安装、配对和卸载

1. 使用本机构建的 ZIP，或由获授权的维护者按下文从 Actions 产物恢复 ZIP。将 ZIP 和对应的 `.sha256` 放在同一目录，运行 `shasum -a 256 -c Crossglide-*.zip.sha256`。核对 JSON 中的版本和 CPU 架构。
2. 双击 ZIP，把 `Crossglide.app` 移到 `/Applications` 或 `~/Applications`。退出已运行的源码版，再从安装目录双击打开。将指针悬停在菜单栏图标上可区分「应用包」和「源码调试」，启动日志也会记录程序路径。临时签名用于受控测试，公开下载需要 Developer ID 签名及公证。
3. 在菜单中选 **Open config folder**。首次启动会在 `~/Library/Application Support/crossglide` 创建证书、私钥和 `agent.toml`。从 `agent.log` 读取本机指纹，在两端的 `peer_fingerprint` 填入对方指纹，然后重启应用。已有配置沿用同一目录。Mac 控制输入需要在系统设置中为安装版授权辅助功能。
4. 勾选 **Start at login** 后，运行下方命令核对路径。输出应以安装目录的 `Crossglide.app/Contents/MacOS/crossglide` 结尾。已有源码登录项在安装版启动时迁移。再启动源码版调试时仍保留安装版登录目标。只用源码时继续按原方式运行 `just tray` 或 `scripts/tray.command`。
5. 卸载时先取消 **Start at login**，退出菜单栏应用，再将安装的 `Crossglide.app` 移至废纸篓。配置和配对身份可保留供重装使用。若需清除配对数据，另行删除配置目录，下次须重新交换指纹。

```sh
plutil -extract ProgramArguments.0 raw -o - ~/Library/LaunchAgents/com.crossglide.tray.plist
```

## 维护者构建与公证

在原生 Mac 上安装 Rust、CMake、Python 3 和 Xcode 命令行工具，运行 `python3 packaging/macos/package.py`。脚本按当前 Rust 主机目标构建锁定的 release 二进制，从 Cargo 元数据读取版本，从 Mach-O 读取架构。默认使用 ad-hoc 测试签名。用 `ditto` 归档并重新解压验证签名后，在 `target/package-macos/` 输出 ZIP、SHA-256 文件和 JSON。

The packaging workflow can be started manually or called by a release workflow through `uses: ./.github/workflows/package-macos.yml`. It produces the `Crossglide-macos-${{ runner.arch }}` Actions artifact.

作业将测试包上传后按产物 ID 下载，再执行 `python3 packaging/macos/verify.py target/download-macos`。脚本核对 ZIP 校验和、JSON、签名和标准库声明，在两个临时 HOME 启动安装版。它调用与菜单共用的登录项写入和移除函数，核对首次启用后的程序路径，再由隔离的 LaunchAgent 启动安装版，确认两端交换指纹后建立连接，最后清除测试安装。运行记录包含检出的 SHA、产物链接和 ZIP 校验和。本机可对 `target/package-macos` 执行相同的验收，需要已登录的 macOS 图形会话。

Private repository artifacts contain the ZIP. Public repository artifacts contain the encrypted `.zip.enc` file, the original ZIP checksum, and the JSON manifest. A manual run generates a one-time passphrase and decrypts the ZIP within the job for verification. To install that build separately, check out the same commit and build it locally.

公开仓库的发布工作流调用本作业时，默认启用交接。维护者用 `openssl rand -hex 32` 生成单行口令，保存为发布工作流可用的 Actions secret `MACOS_PACKAGE_KEY`。调用方将其显式传给构建作业和获授权的验收作业。以下片段在两个独立的运行器之间交接同一个 ZIP，口令缺失时构建作业会报错。

```yaml
jobs:
  package:
    uses: ./.github/workflows/package-macos.yml
    secrets:
      package_key: ${{ secrets.MACOS_PACKAGE_KEY }}
  verify:
    needs: package
    runs-on: macos-latest
    steps:
      - uses: actions/download-artifact@v4
        with:
          artifact-ids: ${{ needs.package.outputs.artifact_id }}
          merge-multiple: true
          path: package
      - name: 解密并核对原始 ZIP
        working-directory: package
        env:
          PACKAGE_KEY: ${{ secrets.MACOS_PACKAGE_KEY }}
        run: |
          for encrypted in *.zip.enc; do
            openssl enc -d -aes-256-cbc -pbkdf2 -pass env:PACKAGE_KEY -in "$encrypted" -out "${encrypted%.enc}"
          done
          shasum -a 256 -c Crossglide-*.zip.sha256
```

解密后的 ZIP 供获授权的作业内部验收。公开发行仍需满足下述许可条件。

正式签名需要 Apple Developer Program 的 **Developer ID Application** 证书和私钥。先将其导入构建机解锁的钥匙串，允许 `codesign` 访问，再设置 `CROSSGLIDE_SIGN_IDENTITY` 为证书名或指纹。脚本启用 Hardened Runtime 并为证书签名请求时间戳。使用 Xcode 的 `xcrun notarytool store-credentials` 创建钥匙串配置（Apple ID、团队 ID、应用专用密码，或 App Store Connect API 密钥）。将配置名传给 `CROSSGLIDE_NOTARY_PROFILE`，脚本提交 ZIP、等待结果、装订并验证票据，再生成最终 ZIP 和校验信息。凭据由发布环境注入。可在干净 Mac 上用 `spctl --assess --type execute --verbose Crossglide.app` 核对正式包。

## Bundle notices and binary distribution

Under `Contents/Resources`, `LICENSE` contains the 0BSD license for Crossglide-owned code. `COPYRIGHT-library.html` comes from the build toolchain’s sysroot and covers the linked Rust standard library and its components. `THIRD-PARTY.txt` lists each external crate in the Mac target’s normal dependency tree with its version, license and upstream URL. It includes license, copyright and NOTICE files from the crate archives, including libopus’s COPYING and ring’s BoringSSL notices.

For archives that omit license files, the packager includes reviewed upstream notices for dasp, objc2, dtor, lyon, pathfinder, profiling, stacksafe, svg_fmt, taffy and zune-inflate. It also includes MIT terms and manifest author credits for realfft and the releases listed in `MIT_FROM_MANIFEST`. When updating a dependency, check its archive and the version-specific entries in the [packaging script](package.py). The build stops if a linked archive lacks notices and has no reviewed fallback.

The Mac binary links GPUI 0.2.2, cpal and gethostname under Apache-2.0. The locked version of ring declares `Apache-2.0 AND ISC`. Developers can build and test the app locally from source. Before distributing the binary, verify the packaged licenses and notices against the linked dependencies and provide corresponding source where their licenses require it. [Design and dependencies](../../docs/DESIGN.md#licence-and-dependencies)
