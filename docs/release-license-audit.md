# Installer redistribution review

The release caller requires a distribution decision for each candidate installer. Approval identifies the exact build, download and license audit. A missing decision keeps the encrypted Mac ZIP or Windows verification metadata in the package-check path. The inert Windows handoff fixture and the signed Mac fixture have their own verified inventories.

## Locked dependencies and shipped components

The following inventory comes from the 0.1.5 workspace at `f6bc669`. Each count includes five Crossglide workspace packages licensed under 0BSD. Cargo's normal dependency tree also includes procedural macros used during compilation. The checkout, target, toolchain and installed files determine the evidence for each later build.

| Target | Locked normal packages | Materials in the installer |
| --- | ---: | --- |
| `aarch64-apple-darwin` | 481 | Signed tray, bundle metadata and signature resources, project license, third-party notices and Rust library copyright |
| `x86_64-apple-darwin` | 485 | Same bundle layout, with the x86_64 target's dependency selection |
| `x86_64-pc-windows-msvc` | 183 | Signed MSI containing the signed tray and three notice files. The tray embeds the driver DLL, INF, catalog and test certificate. |

The Mac tray links GPUI 0.2.2 and uses its Apache-2.0 Metal shaders. Windows uses tao 0.37.0. Both targets use quinn 0.11.12 (MIT OR Apache-2.0), rustls 0.23.46 (Apache-2.0 OR ISC OR MIT) and ring 0.17.14 (Apache-2.0 AND ISC). The notice collector includes ring's BoringSSL, fiat and other bundled notices. The opus 0.4.0 wrapper (MIT/Apache-2.0) and opusic-sys 0.7.5 (BSD-3-Clause) include the vendored libopus terms. Unicode data carries additional terms in the packages that declare Unicode-3.0. Both targets include option-ext 0.2.0 under MPL-2.0. The notices identify its corresponding source archive. Check applicability and source availability for the exact released inputs.

The Rust toolchain supplies its library copyright file. macOS supplies the frameworks and libraries reported by `otool -L` on the tray. The packager rejects external dynamic libraries. Crossglide launches separately installed UxPlay for AirPlay. The ZIP and MSI inventories exclude UxPlay and GStreamer. On Windows, review both PE import lists and the embedded driver's WDK, MSVC runtime, sample blob, catalog and certificate evidence. [Windows installed-build review](windows-distribution.md)

To reproduce the target selections from the release checkout, run the following.

```sh
for target in aarch64-apple-darwin x86_64-apple-darwin x86_64-pc-windows-msvc; do
    cargo tree --locked --target "$target" -p crossglide-ui -e normal --prefix none --format '{p}|{l}'
done
```

## Decide on the downloaded ZIP

After the Mac installation smoke verifies the extracted app and compares its resources to the locked source and toolchain, `audit_macos.py inspect` enumerates the ZIP members and SHA-256 digests, dependency names, versions and license declarations. It checks the project license, notice headers and MPL source references in the archive. Review each entry, including native libraries, embedded resources and source obligations. Compare the verified archive SHA-256 to the producer's digest and the requested Actions artifact ID to the producer's ID.

The release job prints the inventory and a pending decision template. If the review succeeds, record the decision on reviewed `main` at `packaging/release/macos/approvals/RUN_ID-RUN_ATTEMPT.json`. Copy the identity fields exactly, set `decision` to `approved` and give the review rationale under `evidence`. The approval binds the ZIP digest, audit digest, artifact ID, commit, version, target, repository and producing run attempt. New bytes or a new attempt require a fresh decision. Leave unresolved artifacts in build verification. [Release guide](RELEASING.md)
