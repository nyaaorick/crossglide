//! Installed MSI update entry points. The helper must outlive the image MSI replaces.
use anyhow::{Context, Result, bail, ensure};
use std::ffi::{OsStr, OsString};
use std::fs::{self, OpenOptions};
use std::io::Write;
#[cfg(windows)]
use std::os::windows::process::CommandExt;
use std::process::{Child, Command, Stdio};

const TRANSACTION: &[u8] = include_bytes!("../../../../packaging/windows/installed-update.ps1");

// Pass the embedded script through stdin so no installed helper file has to be replaced
// while it is running. Parameters remain data, even when a path contains shell syntax.
const INVOKE: &str = r#"
$ErrorActionPreference = 'Stop'
$p = @{ Operation=$env:CG_OPERATION; InstalledVersion=$env:CG_VERSION }
if ($env:CG_MANIFEST) { $p.Manifest = $env:CG_MANIFEST }
if ($env:CG_ORIGINAL) { $p.InstalledMsi = $env:CG_ORIGINAL }
if ($env:CG_TEST_PIN) { $p.TestThumbprint = $env:CG_TEST_PIN } else { $p.Publisher = $env:CG_PUBLISHER }
if ($env:CG_OPERATION -eq 'CommitFromTray') {
    $source = [Text.StringBuilder]::new()
    while (($line = [Console]::In.ReadLine()) -cne '# end of embedded transaction') {
        if ($null -eq $line) { throw 'Incomplete embedded transaction' }
        [void]$source.AppendLine($line)
    }
    $scriptText = $source.ToString()
} else {
    $scriptText = [Console]::In.ReadToEnd()
}
& ([ScriptBlock]::Create($scriptText)) @p
exit $LASTEXITCODE
"#;

#[cfg(windows)]
pub(super) fn configured() -> bool {
    // The signing workflow selects the stable channel. A preview builder may
    // inherit a publisher environment variable from the user's terminal.
    cfg!(any(feature = "stable-msi", feature = "msi-update-fixture"))
}

#[cfg(windows)]
pub(super) fn installed() -> bool {
    let Some(local) = dirs::data_local_dir() else {
        return false;
    };
    let Ok(exe) = std::env::current_exe().and_then(fs::canonicalize) else {
        return false;
    };
    fs::canonicalize(local.join("Crossglide/crossglide.exe"))
        .is_ok_and(|installed| installed == exe)
}

#[cfg(windows)]
pub(super) fn prepare_latest() -> Result<bool> {
    #[cfg(feature = "msi-update-fixture")]
    {
        let fixtures = dirs::data_local_dir()
            .context("cannot find LocalAppData")?
            .join("CrossglideUpdateTest/fixture");
        prepare(
            fixtures.join("updater-assets.json").as_os_str(),
            Some(fixtures.join("installed.msi").as_os_str()),
        )
    }
    #[cfg(not(feature = "msi-update-fixture"))]
    prepare(
        OsStr::new(
            "https://github.com/nyaaorick/crossglide/releases/latest/download/updater-assets.json",
        ),
        None,
    )
}

#[cfg(windows)]
pub(super) fn start_apply() -> Result<Child> {
    let mut helper = command("CommitFromTray")?
        .env(super::BACKGROUND_RESTART, "1")
        .stdout(Stdio::piped())
        .spawn()?;
    let input = helper.stdin.as_mut().context("missing helper input")?;
    input.write_all(TRANSACTION)?;
    input.write_all(b"\n# end of embedded transaction\n")?;
    Ok(helper)
}

fn command(operation: &str) -> Result<Command> {
    let local = dirs::data_local_dir().context("cannot find LocalAppData")?;
    let installed = local.join("Crossglide/crossglide.exe");
    ensure!(
        fs::canonicalize(std::env::current_exe()?)? == fs::canonicalize(installed)?,
        "run the updater from the installed Crossglide executable"
    );

    let system = std::env::var_os("SystemRoot").context("cannot find SystemRoot")?;
    let mut cmd = Command::new(
        std::path::Path::new(&system).join("System32/WindowsPowerShell/v1.0/powershell.exe"),
    );
    #[cfg(windows)]
    cmd.creation_flags(0x08000000); // CREATE_NO_WINDOW
    cmd.args([
        "-NoProfile",
        "-NoLogo",
        "-NonInteractive",
        "-Command",
        INVOKE,
    ])
    .stdin(Stdio::piped())
    .env_remove("PSModulePath") // Windows PowerShell must load its own system modules.
    .env("CG_OPERATION", operation)
    .env("CG_VERSION", env!("CARGO_PKG_VERSION"))
    .env_remove("CG_MANIFEST")
    .env_remove("CG_ORIGINAL")
    .env_remove("CG_TEST_PIN")
    .env_remove("CG_PUBLISHER");

    #[cfg(feature = "msi-update-fixture")]
    let directory = {
        let pin = option_env!("CROSSGLIDE_UPDATE_TEST_THUMBPRINT").unwrap_or("");
        ensure!(
            pin.len() == 40 && pin.bytes().all(|b| b.is_ascii_hexdigit()),
            "build the fixture with its signing thumbprint"
        );
        cmd.env("CG_TEST_PIN", pin);
        local.join("CrossglideUpdateTest")
    };
    #[cfg(not(feature = "msi-update-fixture"))]
    let directory = {
        let publisher = option_env!("SIGNPATH_PUBLISHER").unwrap_or("");
        ensure!(
            !publisher.trim().is_empty(),
            "this build has no approved update publisher"
        );
        cmd.env("CG_PUBLISHER", publisher);
        local.join("CrossglideUpdate")
    };

    fs::create_dir_all(&directory)?;
    let log = OpenOptions::new()
        .create(true)
        .append(true)
        .open(directory.join("updater.log"))?;
    cmd.stdout(log.try_clone()?).stderr(log);
    Ok(cmd)
}

fn spawn(mut cmd: Command) -> Result<Child> {
    let mut helper = cmd.spawn().context("start the installed update helper")?;
    helper
        .stdin
        .take()
        .context("missing helper input")?
        .write_all(TRANSACTION)?;
    Ok(helper)
}

/// Stage a newer trusted MSI while the tray keeps serving the session.
pub(crate) fn prepare(manifest: &OsStr, original: Option<&OsStr>) -> Result<bool> {
    let mut cmd = command("Prepare")?;
    cmd.env("CG_MANIFEST", manifest);
    if let Some(msi) = original {
        cmd.env("CG_ORIGINAL", msi);
    }
    let status = spawn(cmd)?.wait()?;
    match status.code() {
        Some(0) => Ok(false),
        Some(10) => Ok(true),
        _ => bail!("MSI preparation failed ({status}), see updater.log"),
    }
}

/// Once the caller approves a safe exit, the helper waits for the installed image
/// to be released, applies the transaction and starts the working tray.
pub(crate) fn commit_on_safe_exit() -> Result<()> {
    spawn(command("Commit")?)?;
    Ok(())
}

pub(crate) fn run(args: impl Iterator<Item = OsString>) -> Result<i32> {
    let args: Vec<_> = args.collect();
    match args.as_slice() {
        [op, manifest, original @ ..] if op == "prepare" && original.len() <= 1 => {
            let staged = prepare(manifest, original.first().map(OsString::as_os_str))?;
            Ok(if staged { 10 } else { 0 })
        }
        [op] if op == "commit" => {
            commit_on_safe_exit()?;
            Ok(0)
        }
        [op] if op == "recover" => {
            spawn(command("Recover")?)?;
            Ok(0)
        }
        _ => bail!("usage: crossglide update prepare MANIFEST [INSTALLED_MSI] | commit | recover"),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn update_commands_reject_runtime_trust_overrides() {
        for args in [
            vec!["commit", "-Publisher", "CN=Other"],
            vec!["prepare", "manifest", "original", "-TestThumbprint"],
            vec!["recover", "directory"],
            vec![],
        ] {
            let error = run(args.into_iter().map(OsString::from)).unwrap_err();
            assert!(error.to_string().contains("usage:"));
        }
    }
}
