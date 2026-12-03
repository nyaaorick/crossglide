# Request Windows release signatures

Issue #44 tracks SignPath Foundation enrollment and the first approved production result. A maintainer can configure the following release path after acceptance. The personal preview and the runner-certificate installer smoke use their existing workflows. [Code signing policy](code-signing.md) · [Windows distribution review](windows-distribution.md)

## Configure the protected path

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

## Build and submit a candidate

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

## Exercise the approval path locally

```sh
python3 -B -m unittest discover -s packaging/release/windows -v
python3 -B -m unittest discover -s packaging/windows -v
```

The local service uses an ephemeral key and redistributable fixture bytes to drive the same request and acceptance phases. The tests exercise both approvals, timeouts, denials, wrong source, swapped artifacts and unexpected publishers. Windows Authenticode, WiX and administrative extraction run in the protected workflow. The separate Windows packaging workflow exercises the installed lifecycle with its runner-local certificate. Record enrollment, actual member decisions, native observations and the Foundation-signed digest in #44.
