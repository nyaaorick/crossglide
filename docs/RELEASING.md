# Release verified installers

Use a reviewed release commit with workspace version 0.1.5 or later. Both installers must match that exact commit. The release run binds the approved installer digests to its updater manifest and signed appcast. Matching version strings alone cannot establish that two builds contain the same changes. The personal preview can ship independently while public installers await approval. [Personal preview releases](personal-preview.md) · [Code signing policy](code-signing.md)

## Check the release caller with fixtures

Check out the reviewed branch or tag containing `.github/workflows/release.yml`. Create a single-line random passphrase for the fixture handoff and store it as the Actions secret `MACOS_PACKAGE_KEY`. For example, pipe `openssl rand -hex 32` into `gh secret set MACOS_PACKAGE_KEY` when first configuring the repository. Use the same secret for the producer and the independent Mac verification job.

From the reviewed checkout, select a remote branch or tag pointing to HEAD. Replace `main` below if using another ref. The caller compares the requested commit with the GitHub event SHA before packaging.

```sh
commit=$(git rev-parse HEAD)
ref=main
gh workflow run release.yml --ref "$ref" -f commit="$commit" -f distribution=fixture
gh run list --workflow release.yml --commit "$commit"
```

An authorized workflow on the reviewed commit can invoke the same checks directly. The caller permits the conditional publication job to write a Release. Every job executed in fixture mode uses read-only repository permissions.

```yaml
jobs:
  installers:
    permissions:
      contents: write
    uses: ./.github/workflows/release.yml
    with:
      commit: ${{ github.sha }}
      distribution: fixture
    secrets:
      MACOS_PACKAGE_KEY: ${{ secrets.MACOS_PACKAGE_KEY }}
```

The Mac producer uploads an encrypted ZIP, its checksum and verification metadata. It records the artifact ID and verified ZIP digest. A fresh macOS runner requests that ID, decrypts with the caller's secret, checks the original digest, and verifies the package identity, architecture, version and signature. The Windows producer runs the real installer checks and uses the explicitly redistributable MSI-shaped text fixture for the upload round trip. The successful fixture run stages the two installers, `updater-assets.json` and a disposable-key-signed `appcast.xml` as one Actions artifact.

To exercise the failure paths, submit separate fixture runs for the same commit and retain each run URL. The missing-key run must stop before the encrypted handoff. The wrong-key run must fail recovery. The replacement run must reject the digest. For the unavailable-ID run, compare the producer's ID and digest with the ID the consumer requested in the summary, then check that the download failed and the publishing job was skipped. None of these runs should create a GitHub Release asset. [Earlier same-job download and handoff findings](https://github.com/nyaaorick/crossglide/issues/27)

```sh
for fault in missing-key wrong-key replacement unavailable-id; do
  gh workflow run release.yml --ref "$ref" -f commit="$commit" -f distribution=fixture -f fault="$fault"
done
```

## Review an installer candidate

For a manual candidate run, configure the repository secrets `MACOS_DEVELOPER_ID_P12`, `MACOS_DEVELOPER_ID_PASSWORD`, `MACOS_DEVELOPER_ID_IDENTITY`, `MACOS_NOTARY_KEY_P8`, `MACOS_NOTARY_KEY_ID` and `MACOS_NOTARY_ISSUER`. A reusable caller passes these secrets under the same names.

1. Configure the Developer ID and notarization secrets for the combined candidate as described in the [Mac build guide](../packaging/macos/README.md). Use the ordinary native workflows for test signing when public Mac credentials are unavailable. Dispatch `release.yml` with `distribution=candidate` on the eligible release ref. For publication, use the existing `vVERSION` tag at the chosen commit and set `publish=true` on that run. A later run generates new bytes and needs its own review. The public Windows-only preview and the first Foundation-signed build are tracked separately. [Windows preview #42](https://github.com/nyaaorick/crossglide/issues/42) · [Foundation signing #44](https://github.com/nyaaorick/crossglide/issues/44)
2. Configure the Sparkle signing key pair as described below. On reviewed `main`, save the protected SignPath workflow's final `accept-msi` JSON receipt under `packaging/release/windows/signed/COMMIT.json`, replacing `COMMIT` with the full release SHA. Set the secret `WINDOWS_SIGNED_MSI_URL` to an HTTPS download of those exact signed bytes and the variable `WINDOWS_UPDATE_PUBLISHER` to the approved certificate subject. The Windows job checks the receipt and installs the signed result for the payload audit. [SignPath approval procedure](#request-windows-release-signatures)
3. Review the extracted Mac bundle's licenses and notices against the actual locked target and bundled components. Review the Windows installed file inventory, linked dependencies, PE imports and embedded driver. Crossglide-owned code uses 0BSD. The Mac build links GPUI under Apache-2.0, and the QUIC crypto implementation brings ring and its BoringSSL notices. UxPlay is a separately installed executable. Record unresolved obligations and keep that build in verification until they are resolved. [Release license audit](release-license-audit.md) · [Windows distribution guide](windows-distribution.md)
4. Use the decision templates printed by the jobs. Record the rationale for the exact bytes and run attempt on reviewed `main` at `packaging/release/macos/approvals/RUN_ID-RUN_ATTEMPT.json` and `packaging/release/windows/approvals/RUN_ID-RUN_ATTEMPT.json`. The combined caller downloads the MSI by the ID from the Windows handoff and compares the MSI and manifest hashes with P39's approved values before including it.
5. Publication creates a draft for the version tag and downloads all its files. The verifier requires the macOS ZIP, Windows MSI, exact updater manifest and signed appcast, checking the bytes against the assembler and producer records. The workflow rechecks the tag before making the release public and marking it Latest. If draft verification fails, inspect the retained draft before retrying. Retain the run URL, commit, version, target, requested and produced artifact IDs, and package SHA-256 with the release record. For installation, read `updater-assets.json` and select the ZIP or MSI for your architecture. Compare the SHA-256 of your download with that entry before opening it.

| Package | Verify a download | Install location |
| --- | --- | --- |
| macOS ZIP | `shasum -a 256 Crossglide-*.zip` | Move `Crossglide.app` to `/Applications` or `~/Applications` before starting it. |
| Windows x86_64 MSI | `Get-FileHash .\Crossglide-*.msi -Algorithm SHA256` in PowerShell | The per-user MSI installs the tray at `%LOCALAPPDATA%\Crossglide\crossglide.exe`. |

## Update an installed Windows release

The Windows entry in `updater-assets.json` maps the release version to `Crossglide-VERSION-windows-x86_64.msi` next to the manifest on the same Release. It must identify platform `windows`, architecture `x86_64`, target `x86_64-pc-windows-msvc` and the MSI SHA-256. The installed updater accepts a newer stable three-part MSI version. Preparation and commit check the MSI’s Windows Installer platform, UpgradeCode, product and tray versions, digest and trusted embedded Authenticode signature.

The installed tray checks the Latest release's manifest in the background. **Automatic updates** controls periodic checks. **Check Now** requests one check, including when periodic checks are off. The menu reports the running version and update status. A staged upgrade waits for local input and an idle AirPlay receiver before restarting the tray. Pairing and settings stay in the user's config directory.

For a manual recovery or release verification, run these commands from PowerShell as the user who installed Crossglide. Supply a downloaded release manifest or its HTTPS URL. On the first update, the updater fetches the working MSI from its `vVERSION` Release and matches its product and package codes to the installed registration. You can also supply that signed installer as a local file. Subsequent updates reuse the retained MSI.

```powershell
$tray = Join-Path $env:LOCALAPPDATA 'Crossglide\crossglide.exe'
& $tray update prepare .\updater-assets.json .\original.msi | Out-Null
if ($LASTEXITCODE -eq 10) {
    & $tray update commit | Out-Null
}
```

Preparation returns 10 when staged, 0 when already current or newer, and 1 on failure. Commit launches a helper that waits for all copies of the installed executable to exit. Return input control and stop active display sessions before quitting the tray. The helper upgrades the MSI in place and starts the tray from its registered path. The transaction commits after the tray reports five seconds of agent readiness. A trial startup failure triggers restoration of the working MSI and login command followed by a verified restart. After an interruption, run `& $tray update recover | Out-Null` and quit the tray when safe. Diagnostics are in `%LOCALAPPDATA%\CrossglideUpdate\updater.log`.

The explicit Windows package workflow uses three distinguishable application builds, a disposable test signer pinned at compile time, and a separate fixture cache. The baseline tray automatically installs its signed successor from a local fixture. The smoke checks the migrated login command, pinned peer handshake, failed-agent rollback and the restored login command alongside the existing installation and driver smoke checks. To exercise the same release selection and transaction on Linux, install PowerShell 7 (`pwsh`) and run `python3 -B packaging/windows/test_installed_update.py -v`. This uses the release assembler and substitutes Windows observations at the MSI, certificate, registry and process boundaries. Native Windows installation, device observations and production signatures were skipped on Linux. Record actual signing and publication against the corresponding release.

## Native verification and signing

On a Mac with a logged-in graphical session, run `python3 packaging/macos/package.py`, then `python3 packaging/macos/verify.py target/package-macos` for the ad-hoc test package. The stable bundle identifier is `com.crossglide.tray`. The installation smoke opens copies of the downloaded app in isolated home directories, exchanges fingerprints, tests the installed LaunchAgent and removes the temporary installations. The P5 hosted acceptance exercised the same-job download. The independent handoff requires its own run record for the selected candidate. [Mac acceptance run](https://github.com/nyaaorick/crossglide/actions/runs/46863833072/job/143399824011) · [Mac packaging and install steps](../packaging/macos/README.md)

For a Developer ID build, import the **Developer ID Application** certificate and private key into the builder's unlocked keychain. Store notarization credentials with `xcrun notarytool store-credentials crossglide-release`, then run the following with your certificate identity. The packager signs with the hardened runtime and a timestamp, submits the archive, staples and validates the ticket, and creates the final ZIP and checksum under `target/package-macos/`. Check the extracted app with `spctl --assess --type execute --verbose Crossglide.app`.

```sh
CROSSGLIDE_SIGN_IDENTITY='Developer ID Application: NAME (TEAMID)' \
CROSSGLIDE_NOTARY_PROFILE=crossglide-release python3 packaging/macos/package.py
```

On Windows, install WiX 4.0.6 and configure the SDK signing tools and a test certificate, then run `python packaging/windows/package.py` on x64. Outputs go under `target/package-windows/`. The native `package-windows.yml` workflow provisions the disposable runner and runs `packaging/windows/verify.ps1` against the signed MSI. P6's checks cover the Start menu entry, installed pairing and settings, login toggle, driver installation, upgrade from a lower-version MSI using the stable UpgradeCode, and uninstall. P33 checks the signed MSI and installed EXE product name, version and digest after clean install and upgrade. [Windows installer #19](https://github.com/nyaaorick/crossglide/pull/19) · [Product identity #66](https://github.com/nyaaorick/crossglide/pull/66) · [Windows build and install steps](../packaging/windows/README.md)

The owner's earlier personal preview record includes paired Mac and Windows installations, preserved settings and installed login targets. Use fresh native observations for a new installer whenever the devices are available. On Linux, record Mac and Windows device observations as skipped and keep local fixture results distinct from hosted or owner-device evidence. Routine merge validation uses the Crossglide local gate and independent review. [Owner installation baseline](releases/personal-preview-baseline.md) · [Local merge checks](CONTRIBUTING.md#before-you-open-a-pull-request)

## Request Windows release signatures

Issue #44 tracks SignPath Foundation enrollment and the first approved production result. A maintainer can configure the following release path after acceptance. The personal preview and the runner-certificate installer smoke use their existing workflows. [Code signing policy](code-signing.md) · [Windows distribution review](windows-distribution.md)

### Configure the protected path

1. Protect `main` with member review for source, dependency, workflow and packaging changes. Create the GitHub environment `signpath-release`, restrict deployments to the `main` branch, and require a trusted member to review deployments. Keep the signing credential solely in this environment. Review the workflow and commit shown on the deployment before granting access.
2. In the accepted Foundation organization, link the Crossglide project to the GitHub.com trusted build system and the `nyaaorick/crossglide` repository. Configure the production certificate and policy for member approval on **every request**. Give the workflow identity submitter access only. The repository owner has the approver role. Require the approved repository and protected main source, and use the GitHub connector's verified origin when reviewing the workflow, run and commit. [SignPath GitHub integration](https://docs.signpath.io/trusted-build-systems/github)
3. Configure two ZIP artifact configurations. The first Authenticode-signs only the root file `crossglide.exe`. The second signs only the outer `Crossglide.msi`. Preserve the names and packaged EXE. Store the following settings in the GitHub environment.

| Setting | Value supplied by the maintainer |
| --- | --- |
| Secret `SIGNPATH_API_TOKEN` | Token for the production policy's submitter |
| `SIGNPATH_ORGANIZATION_ID` | Accepted organization ID |
| `SIGNPATH_PROJECT` and `SIGNPATH_POLICY` | Crossglide project slug and member-approved production policy slug |
| `SIGNPATH_EXE_CONFIGURATION` and `SIGNPATH_MSI_CONFIGURATION` | Respective artifact configuration slugs |
| `SIGNPATH_PUBLISHER` | Exact certificate subject as reported by Windows in `SignerCertificate.Subject` |

Set the repository variable `WINDOWS_UPDATE_PUBLISHER` to that same approved subject for the unsigned build. The build embeds it in the installed updater. Before the first signing request the protected job checks it against `SIGNPATH_PUBLISHER`. When the Foundation accepts Crossglide, use the exact subject on its accepted policy’s certificate. Keep the build variable unset until a publisher is approved. The installed app reads its publisher from the compiled policy. Configure the signer separately for an explicitly built test fixture.

### Build and submit a candidate

The signing service retrieves its inputs from GitHub Actions artifacts. Anyone with artifact download access can retrieve the unsigned EXE and the unsigned MSI containing the signed tray for their one-day retention period. Before enabling a commit, review redistribution of those inputs, including notices, runtime and embedded driver. Record the decision and reviewed full commit. Set the **repository variable** `SIGNPATH_RELEASE_COMMIT` to that SHA only for the release window. Leave it unset until review is complete.

From a checkout of the reviewed release commit at the tip of protected `main`, run the following. The dispatch fails to reach the signing job if the selected commit differs from the enabled SHA. To retry, dispatch a new run so both signing requests use its own build artifacts.

```sh
commit=$(git rev-parse HEAD)
gh workflow run signpath-windows.yml --repo nyaaorick/crossglide --ref main -f commit="$commit"
gh run list --repo nyaaorick/crossglide --workflow signpath-windows.yml
```

1. Review the `prepare-exe` summary and the first request in SignPath. Match the repository, protected ref, reviewed commit, run and attempt, immutable artifact ID, EXE digest, project, policy and publisher. When satisfied, approve the EXE request in SignPath. The Windows runner verifies the returned image, its signature and Crossglide product version, then gives those exact signed bytes to WiX.
2. Review the `prepare-msi` summary against the second SignPath request. Check the first request ID, signed EXE digest, MSI input digest and the new artifact ID. Approve the MSI separately. A denial fails the job. Each request can wait up to one hour for approval.
3. Keep the successful `accept-msi` summary and both SignPath request links for #44. The verifier checks the outer signature and MSI contents against the WiX input, reads product metadata, extracts the tray and checks its publisher, version and bytes. The final `sha256` identifies the signed MSI available through the second SignPath request. Remove `SIGNPATH_RELEASE_COMMIT` when the release window closes. At release handoff, compare the downloaded MSI with this digest and verify the installed executable before publication. This signing workflow has read-only repository permissions.

### Exercise the approval path locally

```sh
python3 -B -m unittest discover -s packaging/release/windows -v
python3 -B -m unittest discover -s packaging/windows -v
```

The local service uses an ephemeral key and redistributable fixture bytes to drive the same request and acceptance phases. The tests exercise both approvals, timeouts, denials, wrong source, swapped artifacts and unexpected publishers. Windows Authenticode, WiX and administrative extraction run in the protected workflow. The separate Windows packaging workflow exercises the installed lifecycle with its runner-local certificate. Record enrollment, actual member decisions, native observations and the Foundation-signed digest in #44.

## Prepare an installed Mac update

The installed helper reads a Sparkle 2.9 signed RSS appcast. The signed app's
`SUFeedURL`, `SUPublicEDKey` and `CrossglideUpdateChannel` select the feed,
the raw base64 Ed25519 public key and the channel. The helper verifies the
appcast before selecting a download, then verifies the exact ZIP length and
Ed25519 enclosure signature before extracting it. The replacement must carry
the same trust settings as the installed app. [Sparkle appcast and archive signing](https://sparkle-project.org/documentation/publishing/)

| Source in the verified Release | Appcast entry |
| --- | --- |
| `updater-assets.json` version and Mac target | Numeric `sparkle:version`, `sparkle:os="macos"` and `sparkle:hardwareRequirements` of `arm64` for `aarch64-apple-darwin` or `x86_64` for `x86_64-apple-darwin` |
| `Crossglide-VERSION-macos-ARCH.zip` with its approved SHA-256 | `enclosure` with the ZIP's byte length, `sparkle:edSignature` and URL under `https://github.com/nyaaorick/crossglide/releases/download/vVERSION/` |
| Windows MSI | Consumed by the Windows installer path. The Mac feed contains only Mac enclosures. |

The stable appcast URL is `https://github.com/nyaaorick/crossglide/releases/latest/download/appcast.xml`.
Select the greatest matching stable version newer than the installed version.
The stable release workflow publishes this asset alongside the ZIP referenced in its enclosure.

Set the repository variable `MACOS_SPARKLE_PUBLIC_KEY` before building the Developer ID ZIP and supply the corresponding Ed25519 PEM through the `MACOS_SPARKLE_PRIVATE_KEY` secret. During assembly the workflow checks the public key and feed URL in the approved bundle, signs the ZIP enclosure and appcast, and records the SHA-256 of the complete signed XML. For an independent download check, use the same producer receipts, source checkout and run environment as assembly and set `APPCAST_SHA256` to the recorded digest.

```sh
python3 packaging/release/assets.py verify target/release-assets
```

Retain the ZIP and appcast digests, public key, version, target and smoke log with the matching release record. Feed-enabled trays use the channel sealed into the installed app. Fixture runs use a disposable key during assembly.
For a locally built test tray, pass `--sparkle-public-key "$TEST_PUBLIC_KEY"
--sparkle-test-feed /absolute/path/to/appcast.xml` to `packaging/macos/package.py`.
Generate the appcast with `--fixture` from a fixture manifest and place the ZIP
beside the XML. Test builds use ad-hoc bundle signing, a local file URL and the
`test` channel. Packages built without a Sparkle key have no configured feed.

Feed-enabled packages seal the reviewed helper and its imports in
`Crossglide.app/Contents/Resources/updater`. Install native Python 3.11+ and
OpenSSL 3 in the Homebrew prefix (`/opt/homebrew` or `/usr/local`) before
enabling automatic updates. The menu bar and login item use the same tool paths.
Check `~/Library/Application Support/crossglide/update.log` for helper output.

The helper stores its journal and installed-version record in
`~/Library/Application Support/Crossglide Updates` or `Crossglide Test Updates`
according to the signed channel setting. To inspect or recover the installation
manually, use the same helper with the installed path. The user applying an
update needs write access to the Applications directory containing the app.

```sh
app="$HOME/Applications/Crossglide.app"  # or /Applications/Crossglide.app
export PATH="/opt/homebrew/opt/openssl@3/bin:/usr/local/opt/openssl@3/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
python3 -I -B "$app/Contents/Resources/updater/sparkle_update.py" --app "$app" prepare
```

| Stage | Caller behavior |
| --- | --- |
| `prepare` | The tray may stay open. Exit 0 means no eligible update, 10 means a staged update, and 1 signals failure. |
| `apply-from-tray PID` | Read `ready\n` after preflight validates the stage and checks the requesting PID owns the installed executable and tray lock. At safe exit, write `apply\n`, flush, and quit. Closing stdin before granting permission keeps the stage for later. |
| `apply-on-exit` | After the installed tray exits, run the helper with this command to revalidate and apply the stage. A busy installation keeps the stage. |
| `recover` | After an interruption, run with the original app path to cancel a prepared update, restore an uncommitted exchange, or finish cleanup. If the interrupted candidate is still running, quit it safely first. |

The transaction exchanges bundles at the installed path. Before committing the
version and deleting the backup, it waits for the launched PID, executable,
tray lock and launch-specific input-agent readiness signal. A failed startup
restores and relaunches the previous bundle. The helper keeps its journal
outside the bundle and leaves the login target, settings and pairing files at
their installed locations. [Mac readiness regression and rollback record](personal-preview-macos-evidence.md#gpui-adapter-and-startup-readiness-62)

### Repeat the upgrade and recovery checks

Run these Linux checks after changes to the updater, appcast, or Mac package.

```sh
python3 -B -m unittest discover -s packaging/macos -p 'test_sparkle*.py' -v
python3 -B -m unittest discover -s packaging/release -v
python3 -B -m unittest discover -s packaging/preview/macos -p test_busy_apply.py -v
```

The installed Linux fixture starts two versioned processes from the same
`Crossglide.app/Contents/MacOS/crossglide` path. It uses real Ed25519 signatures,
file locks, a UDP bind and an atomic directory exchange. It checks the running
version, executable path, pairing files, configuration, input preferences and
login plist. A candidate that acquires the tray lock and fails its UDP bind
must roll back before the working version can be staged and started again.

For native evidence, dispatch the Mac package workflow directly or run these
commands in a logged-in Mac graphical session. The smoke builds the next patch
version from a temporary copy of the checkout, adds disposable trust to both
test versions and exercises the installed trays in isolated homes. Its final
upgrade enables automatic checks in the baseline tray and waits for that tray
to stage, apply and relaunch the new version before testing login startup. The workflow
retains the log as `Crossglide-Sparkle-smoke-RUN_ATTEMPT`.

```sh
python3 -B packaging/macos/package.py
python3 -B packaging/macos/run_sparkle_smoke.py target/package-macos/Crossglide-*.zip
```

This change was verified on Linux. Native code signing, Gatekeeper assessment,
GPUI restart, paired reconnection and LaunchAgent startup were skipped on this
host. Record those observations against the exact package when a Mac is available.
