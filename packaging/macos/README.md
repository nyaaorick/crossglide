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

An explicit dispatch of `package-macos.yml` builds the app, signs it ad hoc, uploads the encrypted ZIP with its JSON manifest and SHA-256 sidecar, then downloads the artifact by ID. The runner generates a one-time encryption key for this check. The same layout applies in public and private repositories.

The verifier installs the downloaded app into two isolated home directories. It checks the signature, executable architecture, bundle version, licenses, first launch, paired connection, login item path and uninstall. To run the same smoke on an ad-hoc local build in a logged-in Mac session, use the following commands.

```sh
python3 packaging/macos/package.py
python3 packaging/macos/verify.py target/package-macos
```

The combined release caller selects the source commit and passes its `MACOS_PACKAGE_KEY` secret as `package_key` to the Mac producer. Generate the single-line secret with `openssl rand -hex 32`. The producer returns the artifact ID and verified ZIP digest. The independent receiving job downloads that ID and uses the same secret in the `PACKAGE_KEY` environment variable. From the reviewed checkout, verify a fresh download with the expected values from the caller.

```sh
python3 packaging/macos/handoff.py target/download-macos --version "$VERSION" --sha256 "$ZIP_SHA256"
```

For a release fixture add `--fixture`. It installs a signed, project-owned Mach-O program and verifies its output and notices. For a Developer ID release add `--production`. Keep the recovered `target/download-macos/Crossglide-VERSION-macos-ARCH.zip` within verification until the build-specific redistribution review permits upload. [Combined release and signing guide](../../docs/RELEASING.md)

### Developer ID signing and notarization

On a Mac with an unlocked signing keychain, import the **Developer ID Application** certificate and private key. Use `security find-identity -v -p codesigning` to identify its fingerprint. Store notarization credentials with Xcode's `notarytool`, then build using the identity and profile.

```sh
xcrun notarytool store-credentials crossglide-release --key "$KEY_P8" --key-id "$KEY_ID" --issuer "$ISSUER_ID"
CROSSGLIDE_SIGN_IDENTITY="$CERTIFICATE_SHA1" CROSSGLIDE_NOTARY_PROFILE=crossglide-release python3 packaging/macos/package.py
```

With `production: true` the reusable packaging workflow uses the following caller-provided secrets. Supply these only for a reviewed release source.

| Reusable workflow secret | Value |
| --- | --- |
| `developer_id_p12` | Base64-encoded PKCS#12 export of the Developer ID Application certificate and private key |
| `developer_id_password` | Password protecting the PKCS#12 export |
| `developer_id_identity` | 40 hexadecimal digits from the certificate SHA-1 fingerprint |
| `notary_key_p8` | Base64-encoded App Store Connect team API private key file |
| `notary_key_id`, `notary_issuer` | Key ID and issuer ID for the notarization API key |

The runner imports the identity into a temporary keychain and stores the notary profile there. The packager signs with Hardened Runtime and a secure timestamp, submits the ZIP to Apple, staples and validates the ticket, and archives the stapled app. Both verifiers extract the final ZIP and check the Developer ID requirement, stapled ticket and Gatekeeper assessment. The cleanup step deletes the signing keychain.

## Bundle notices and binary distribution

Under `Contents/Resources`, `LICENSE` contains the 0BSD license for Crossglide-owned code. `COPYRIGHT-library.html` comes from the build toolchain’s sysroot and covers the linked Rust standard library and its components. `THIRD-PARTY.txt` lists each external crate in the Mac target’s normal dependency tree with its version, license and upstream URL. It includes license, copyright and NOTICE files from the crate archives, including libopus’s COPYING and ring’s BoringSSL notices.

For archives that omit license files, the packager includes reviewed upstream notices for dasp, objc2, dtor, lyon, pathfinder, profiling, stacksafe, svg_fmt, taffy and zune-inflate. It also includes MIT terms and manifest author credits for realfft and the releases listed in `MIT_FROM_MANIFEST`. When updating a dependency, check its archive and the version-specific entries in the [packaging script](package.py). The build stops if a linked archive lacks notices and has no reviewed fallback.

The Mac binary links GPUI 0.2.2, cpal and gethostname under Apache-2.0. The locked version of ring declares `Apache-2.0 AND ISC`. Developers can build and test the app locally from source. Before distributing the binary, verify the packaged licenses and notices against the linked dependencies and provide corresponding source where their licenses require it. [Design and dependencies](../../docs/DESIGN.md#licence-and-dependencies)
