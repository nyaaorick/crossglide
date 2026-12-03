# Windows MSI distribution

The default manual run uploads the installed-build JSON and its `.msi.sha256` sidecar. Ordinary pull requests produce no upload. To exercise the complete handoff, dispatch **Verify a Windows preview handoff** with `distribution=fixture`. A real MSI requires a separate decision for its signed bytes in the producing run. [Release entry](../.github/workflows/windows-preview.yml) · [Reusable packaging workflow](../.github/workflows/package-windows.yml)

## What the reviewer receives

The Windows job checks out the event commit, builds the locked release for `x86_64-pc-windows-msvc`, signs the tray, packages it, and signs the MSI. Installed smoke checks the MSI and PE product identities, Start menu launch, login setting, pairing, driver installation, upgrade and uninstall. The candidate review step prints the installed-build manifest and its digest while the MSI is still on the runner.

| Shipped material | Evidence to review |
| --- | --- |
| Installed tray and notices | The MSI File table and install directory contain `crossglide.exe`, `LICENSE`, `THIRD-PARTY.txt` and `COPYRIGHT-library.html`. The audit compares the installed hashes with the signed tray and the notices generated from the candidate source and toolchain. |
| Rust and native dependencies | The report records the Cargo.lock hash, rustc version, exact versions and declared licenses from the tray's Windows normal dependency graph. The bundled texts include upstream notices for vendored Opus and ring's BoringSSL code, the Rust library copyright, and the source archive location for MPL-2.0 option-ext. |
| Runtime | The job enumerates PE imports from the installed tray and extracted driver DLL with `dumpbin /dependents`. Check which imports Windows supplies and which require the separately installed Visual C++ runtime. Any new bundled runtime must appear in the file audit and notice review. |
| Embedded driver | The driver installer extracts the AMD64 DLL, INF, catalog and public test certificate. The audit compares all four hashes with the release inputs, verifies catalog membership of the DLL and INF, and checks the DLL and catalog signer against the bundled certificate. Review the WDK UMDF stub, static MSVC runtime, Windows sample certification-status blob, catalog and certificate trust behavior before approving redistribution. |

At the #22 baseline the locked Windows graph has 183 packages, including five workspace packages. Its declared licenses include 0BSD, Apache-2.0, MIT, ISC, BSD-3-Clause, Unicode-3.0 and MPL-2.0, with Zlib and Unlicense among the alternatives. The checked-in driver DLL imports `ntdll.dll` and `KERNEL32.dll`. The bundled certificate is self-issued to `Crossglide Test Signing`. Its SHA-256 is `7fe66f7b764e529de8ff08eb14f688c39add3ac108a7947e910244de9d74ef74`. The project license covers Crossglide-owned code. Use the installed-build report and applicable third-party terms for the candidate decision. [Driver build inputs](../drivers/touchpad/build.ps1) · [Code signing policy](code-signing.md)

## Approve and hand off a candidate

1. For #42, select the reviewed commit containing #39 and P33. To publish, dispatch the release entry on its existing `windows-preview-vVERSION` tag, select `candidate`, and enable `publish`. For a handoff alone, leave `publish` off. The preview uses a runner-local test certificate.
2. Review the candidate job log. Copy the record printed by `gate.py inspect`. It identifies the repository, commit, version, target, MSI filename, run ID, attempt, MSI SHA-256 and manifest SHA-256. Compare the audit and product identity with that commit and record the basis for the distribution decision, including the embedded driver and runtime.
3. Have the repository owner review the decision on `main` at `packaging/release/windows/approvals/RUN_ID-RUN_ATTEMPT.json`. Keep the printed identity fields and set `decision` to `approved` only after the review succeeds. Include the review rationale in an additional `evidence` field. A denied decision stops the job. The producing job waits up to 30 minutes for a missing record. Each rerun needs a fresh record for its attempt and bytes.
4. The producer resolves the upload selection before calling the artifact action. The run summary records the selected paths, decision, digests and resulting artifact ID. The receiving job downloads that ID, checks the complete file set and both digests, and reads the decision from current `main` again. A revoked decision or a digest mismatch stops the handoff. The combined release caller uses the same package workflow and receiving action. It checks the producer’s `artifact_id`, `sha256` and `manifest_sha256` in the assembly job and repeats the approval and download checks before publishing.
5. Only the explicit candidate prerelease path gets release write permission. It repeats the download and checks, confirms the tag resolves to the selected commit, and publishes the three verified files. The final step downloads the public MSI and records the release URL and SHA-256 for #42.

## Repeat the local checks

From the repository root, run the following on Linux with Ruby, Python 3.11 or later, and the pinned Rust toolchain with `rust-docs` installed.

```sh
python3 -B -m unittest discover -s packaging/windows -v
python3 -B -m unittest discover -s packaging/release/windows -v
```

The selection tests stage an MSI filename beside its JSON and checksum, exercise the workflow's default paths, then introduce an MSI wildcard and a direct action-path mutation. The positive fixture contains only text with an explicit grant to redistribute those exact bytes. Its SHA-256 is `9e66dd0d3a65bf8af39ec9bfd946a1c74ff4ed14caeafd5ad91a3b4bf21ded86`. The fixture exercises the same artifact-ID transfer in the hosted release entry. Linux verification covers a local transfer between separate directories. Native Windows installation, owner-device observations and hosted Actions transfer were skipped for #22. #42 records the first actual candidate decision and public download.
