//! Run the installed bundle's signed Sparkle helper against its sealed feed settings.
use anyhow::{Result, bail};
use objc2_foundation::{NSBundle, NSString};
use std::fs::OpenOptions;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

// Finder and login items need the same native Python and OpenSSL tools as a manual check.
const TOOL_PATH: &str = "/opt/homebrew/opt/openssl@3/bin:/usr/local/opt/openssl@3/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin";

pub(super) struct Sparkle {
    app: PathBuf,
    log: PathBuf,
}

impl Sparkle {
    pub(super) fn locate() -> Option<Self> {
        NSBundle::mainBundle()
            .objectForInfoDictionaryKey(&NSString::from_str("CrossglideUpdateChannel"))?;
        let home = dirs::home_dir()?;
        let exe = std::env::current_exe().ok()?;
        let app = exe.ancestors().nth(3)?;
        if exe != app.join("Contents/MacOS/crossglide")
            || !(app == Path::new("/Applications/Crossglide.app")
                || app == home.join("Applications/Crossglide.app"))
        {
            return None;
        }
        Some(Self {
            app: app.to_owned(),
            log: home.join("Library/Application Support/crossglide/update.log"),
        })
    }

    pub(super) fn apply_command(&self) -> Result<Command> {
        let log = OpenOptions::new()
            .create(true)
            .append(true)
            .open(&self.log)?;
        let mut command = Command::new("/usr/bin/env");
        command
            .env("PATH", TOOL_PATH)
            .args(["python3", "-I", "-B", "-u"])
            .arg(
                self.app
                    .join("Contents/Resources/updater/sparkle_update.py"),
            )
            .arg("--app")
            .arg(&self.app)
            .stdin(Stdio::null())
            .stdout(log.try_clone()?)
            .stderr(log);
        Ok(command)
    }

    pub(super) fn prepare(&self) -> Result<bool> {
        let status = self.apply_command()?.arg("prepare").status()?;
        match status.code() {
            Some(0) => Ok(false),
            Some(10) => Ok(true),
            _ => bail!(
                "Sparkle preparation failed ({status}), see {}",
                self.log.display()
            ),
        }
    }
}
