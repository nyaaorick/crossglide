# Verify a personal preview source tree

The personal preview installer builds an owner-approved Crossglide commit on the machine where it will run. The installed verifier accepts a numeric version such as `0.1.10` and determines the target from the host. It supports native Python on Apple silicon and Intel Macs and on Windows x64.

## Bootstrap the verifier on each machine

1. Install Python 3.11 or newer, Git with HTTPS support, Cargo from the stable Rust toolchain, and OpenSSH with `ssh-keygen -Y verify`. Put the trusted executables on the installer's PATH. For the subsequent local release build, follow the [macOS build prerequisites](../packaging/macos/README.md) or [Windows build prerequisites](../packaging/windows/README.md).
2. Obtain a reviewed copy of `packaging/preview/trust/preview_source.py` through a trusted bootstrap, for example by transferring it directly from the owner's trusted machine. Install it in a directory writable only by the owner and administrators, outside both the application replacement directory and candidate checkouts. Run the installer with a trusted environment and private temporary storage.
3. Transfer the owner's **public** Ed25519 signing key to that directory as `owner.pub`. Run `ssh-keygen -lf owner.pub -E sha256` and compare the entire fingerprint with one read directly from the owner's signing machine or received over a separately authenticated channel. A fingerprint, verifier or replacement key downloaded alongside the candidate cannot establish this trust.
4. For a fresh installation, create an ASCII file named `installed-version` alongside the verifier containing the single word `uninstalled`. For an existing personal preview, recover its version from trusted local installation records. Preserve the file across upgrades. A missing file stops verification. Repeat the independent bootstrap to rotate a pin.

Keep the private SSH key on the owner's signing machine. CI test keys, GitHub verification badges, package signing identities and artifact handoff credentials grant no personal source approval.

## Approve a version

Review the exact commit and its release build inputs. Each workspace crate inherits the workspace version and must have one local entry in `Cargo.lock` at that version. Use a fresh version for new bytes. On the signing machine, set the variables below to the reviewed version, full commit ID and signing key path. In a POSIX shell, create and publish the annotated tag with the approved targets on a single line.

```sh
tag="personal/v$version"
git -c gpg.format=ssh -c user.signingkey="$signing_key" tag -s "$tag" "$commit" -m "repository nyaaorick/crossglide
channel personal
targets aarch64-apple-darwin x86_64-pc-windows-msvc"
git push https://github.com/nyaaorick/crossglide.git "refs/tags/$tag"
```

List only targets approved for those bytes. An Intel Mac uses `x86_64-apple-darwin`. Git's signed tag headers identify the commit and versioned tag name. The three message lines bind them to the repository, channel and targets.

## Prepare from the installed copy

For a verification-only check, run the installed script by absolute path, for example `python3 -I /path/to/installed/preview_source.py 0.1.10` (Windows uses `py -3 -I` and the installed Windows path). It prints the verified version, target and commit, then removes the checkout.

The platform installer imports its trusted copy and prepares the replacement within the context manager:

```python
with verified_source(requested_version) as source:
    prepare_release(source.checkout, source.version, source.target)
```

Here `prepare_release` stands for the platform installer's existing release build and staging step. The installer must build from this checkout and retain its prepared artifact before the context exits. Verification creates a private temporary repository, discovers the exact tag ref on GitHub and fetches its advertised object ID. It checks the SSH signature in Git's namespace against the pinned key, checks the signed fields, checks out the direct commit, and compares the files, modes and blob hashes against its tree. Every signed path must appear with its exact spelling, including on case-insensitive volumes. Extra files and links also fail verification. The verifier queries Cargo metadata offline to identify all workspace members, including implicit path dependencies, and checks their inherited and locked versions. No candidate build script runs during these checks.

Verification leaves the installed version intact. The trusted platform installer must serialize verification and application with its installation transaction, recheck version eligibility if applying later, and atomically record the new installed version only when startup succeeds. Recovery must preserve the version corresponding to the working installation. The temporary path expires when the context closes. Never cache it or rebuild later by resolving the tag name again.

On macOS, use the [installed prepare, apply and recovery commands](personal-preview-macos.md).

After bootstrapping the platform helper, you can [enable background updates in the installed tray](personal-preview.md).

## Repeat the local source checks

From the repository root, run `python3 -B packaging/preview/trust/test_preview_source.py -v` on the Mac. The suite uses a temporary publishing repository, disposable SSH keys and an isolated installed state through the same verification and checkout entry used by the installer. It does not require an owner key or a published preview.

On Windows, use the [Windows personal preview helper](personal-preview-windows.md) to prepare, apply and recover an approved local build.
