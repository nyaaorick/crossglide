# Installed personal preview 0.1.1

The owner's Apple silicon Mac and Windows 11 x64 PC both run personal preview 0.1.1 with background updates enabled. The following observations come from the [baseline installation record in #40](https://github.com/nyaaorick/crossglide/issues/40#issuecomment-7357278306).

| Source approval | Recorded value |
| --- | --- |
| Signed tag | `refs/tags/personal/v0.1.1` |
| Tag object | `24fc5f0504368f47cb7fadd439a6e263d727c370` |
| Approved commit | `3ab0bf0e7758111afa1b9f8fe4b07b33e2f1390f` |
| Source publisher fingerprint pinned on both machines | `SHA256:pFX1qjKBrjbQf2V68PltTTjGfzLI2XkhtnS4FtPJyhw` |

## Native builds and installations

| Approved target | Package | SHA-256 |
| --- | --- | --- |
| `aarch64-apple-darwin` | Apple silicon ZIP on the [0.1.1 GitHub Release](https://github.com/nyaaorick/crossglide/releases/tag/personal/v0.1.1) | `57edb6e7df843462d7115b35d0aa09f9ccd23f0157c1a5017ead84d2ed418721` |
| `x86_64-pc-windows-msvc` | MSI built and verified on the owner's PC, signed with the authorized current-user preview certificate | `786a275079d8e89e36315666686938323a1e0fbb61c99d176295cbe40d484087` |

On the Mac, 0.1.1 started from the original installation path. The owner verified the pairing files, preferences and login target.

On Windows, the tray ran in the signed-in desktop session. The installed version marker read `0.1.1`, and the enabled login entry pointed to the installed executable. The owner verified pairing and preferences and retained a copy of the MSI in Downloads. [Issue #22 tracks public MSI distribution](https://github.com/nyaaorick/crossglide/issues/22).

## First automatic upgrade

Prepare 0.1.2 as a version-only change from the approved commit above, using the same publisher and signed-source channel for both targets. Leave the installed apps, external helpers, updater state, settings and publisher pins in place. Let each tray discover, stage and apply the release on its normal schedule.

[Issue #40](https://github.com/nyaaorick/crossglide/issues/40) tracks publication and the first automatic upgrade on both devices. Record the running version, reconnection with the existing pairing, preferences and startup from the existing login paths there. If an update fails, record the step where it stopped. Subsequent feature work ships in the [versioned releases in #5](https://github.com/nyaaorick/crossglide/issues/5).
