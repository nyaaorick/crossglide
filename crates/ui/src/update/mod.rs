//! Installed tray update entry points and background personal preview checks.
#[cfg(any(windows, test))]
pub(crate) mod windows;

use std::fs::{self, OpenOptions};
use std::io::{BufRead, BufReader, Write};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::mpsc::{self, Receiver};
use std::thread;
use std::time::Duration;

use crate::airplay::Activity;
use anyhow::{Context, Result, ensure};
use crossglide_agent::touch;
use tracing::{error, info};

const CHECK_INTERVAL: Duration = Duration::from_secs(3600);
const IDLE_POLL: Duration = Duration::from_secs(2);
const BACKGROUND_RESTART: &str = "CROSSGLIDE_BACKGROUND_RESTART";

struct Installation {
    helper_dir: PathBuf,
    bundle: Option<PathBuf>,
}

impl Installation {
    fn locate() -> Option<Self> {
        let exe = std::env::current_exe().ok()?;
        #[cfg(target_os = "macos")]
        {
            use objc2_foundation::{NSBundle, NSString};

            // A feed-enabled installation must never stage a personal source build,
            // including when the user previously enabled the preview helper.
            if NSBundle::mainBundle()
                .objectForInfoDictionaryKey(&NSString::from_str("CrossglideUpdateChannel"))
                .is_some()
            {
                return None;
            }
            let home = dirs::home_dir()?;
            let app = exe.ancestors().nth(3)?;
            if exe != app.join("Contents/MacOS/crossglide")
                || !(app == Path::new("/Applications/Crossglide.app")
                    || app == home.join("Applications/Crossglide.app"))
            {
                return None;
            }
            Some(Self {
                helper_dir: home.join("Library/Application Support/Crossglide Preview"),
                bundle: Some(app.to_owned()),
            })
        }
        #[cfg(windows)]
        {
            let local = dirs::data_local_dir()?;
            let installed = local.join("Crossglide/crossglide.exe");
            if fs::canonicalize(installed).ok()? != fs::canonicalize(exe).ok()? {
                return None;
            }
            Some(Self {
                helper_dir: local.join("CrossglidePreview"),
                bundle: None,
            })
        }
        #[cfg(not(any(windows, target_os = "macos")))]
        {
            let _ = exe;
            None
        }
    }

    fn enabled(&self) -> bool {
        self.helper_dir.join("background-python").is_file()
    }

    fn command(&self) -> Result<Command> {
        let interpreter = fs::read_to_string(self.helper_dir.join("background-python"))?;
        let interpreter = Path::new(interpreter.trim());
        ensure!(
            interpreter.is_absolute(),
            "expected an absolute Python path"
        );
        let mut command = Command::new(interpreter);
        command
            .current_dir(&self.helper_dir)
            .env_remove("CARGO_TARGET_DIR")
            .args(["-I", "-B", "-u"])
            .arg(self.helper_dir.join("preview.py"));
        if let Some(app) = &self.bundle {
            command.arg("--app").arg(app);
        }
        match fs::read_to_string(self.helper_dir.join("background-path")) {
            Ok(path) => {
                let path = path.trim();
                ensure!(
                    std::env::split_paths(path).all(|p| p.is_absolute()),
                    "background-path must contain only absolute search directories"
                );
                command.env("PATH", path);
            }
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
            Err(e) => return Err(e.into()),
        }
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            command.creation_flags(0x08000000); // CREATE_NO_WINDOW
        }
        let log = OpenOptions::new()
            .create(true)
            .append(true)
            .open(self.helper_dir.join("background.log"))?;
        command
            .stdin(Stdio::null())
            .stdout(log.try_clone()?)
            .stderr(log);
        Ok(command)
    }

    fn check(&self) -> Result<bool> {
        let status = self.command()?.arg("check").status()?;
        match status.code() {
            Some(0) => Ok(false),
            Some(10) => Ok(true),
            _ => anyhow::bail!("preview check failed ({status}), see background.log"),
        }
    }

    fn apply_if_idle(&self, receiver: &Activity) -> Result<bool> {
        let mut command = self.command()?;
        #[cfg(unix)]
        {
            // A login LaunchAgent can reap children in the exiting tray's process group.
            use std::os::unix::process::CommandExt;
            command.process_group(0);
        }
        let mut child = command
            .env(BACKGROUND_RESTART, "1")
            .arg("apply-from-tray")
            .arg(std::process::id().to_string())
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()?;
        let mut ready = String::new();
        let mut output = BufReader::new(child.stdout.take().expect("piped stdout"));
        let result = (|| {
            output.read_line(&mut ready)?;
            ensure!(
                ready.trim_end() == "ready",
                "preview helper did not confirm readiness, see background.log"
            );
            if !self.enabled() {
                return Ok(false);
            }
            let mut request = child.stdin.take().expect("piped stdin");
            Ok(receiver.commit_if_idle(|| {
                touch::with_idle_update_exit(|| request.write_all(b"apply\n"))
            })?)
        })();
        if !matches!(result, Ok(true)) {
            // EOF cancels the helper without applying, including when a handoff
            // started during its preflight. Reap it before the next attempt.
            drop(child.stdin.take());
            child.wait()?;
        }
        result
    }

    fn cycle(&self, receiver: &Activity) -> Result<bool> {
        if !self.check()? {
            return Ok(false);
        }
        info!("personal preview is staged");
        while self.enabled() {
            if receiver.idle() && touch::update_idle() && self.apply_if_idle(receiver)? {
                return Ok(true);
            }
            thread::sleep(IDLE_POLL);
        }
        Ok(false)
    }
}

pub(super) fn start(receiver: Activity) -> Receiver<()> {
    let (exit, requests) = mpsc::channel();
    if let Some(installation) = Installation::locate().filter(Installation::enabled) {
        let worker = thread::Builder::new()
            .name("preview-update".into())
            .spawn(move || {
                // A recovered tray also inherits this flag. Keep a rejected startup
                // from immediately cycling through another replacement and recovery.
                let first_check = if std::env::var_os(BACKGROUND_RESTART).is_some() {
                    CHECK_INTERVAL
                } else {
                    Duration::from_secs(30)
                };
                thread::sleep(first_check);
                while installation.enabled() {
                    match installation
                        .cycle(&receiver)
                        .context("background personal preview update")
                    {
                        Ok(true) => {
                            let _ = exit.send(());
                            break;
                        }
                        Ok(false) => {}
                        Err(e) => error!("{e:#}"),
                    }
                    thread::sleep(CHECK_INTERVAL);
                }
            });
        if let Err(e) = worker {
            error!("cannot start preview update worker: {e}");
        }
    }
    requests
}
