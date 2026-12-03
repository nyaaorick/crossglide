//! Schedule installed updates without blocking the tray or an active session.
#[cfg(target_os = "macos")]
mod macos;
#[cfg(any(windows, test))]
pub(crate) mod windows;

use std::fs::{self, OpenOptions};
use std::io::{BufRead, BufReader, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::mpsc::{self, Receiver, RecvTimeoutError, SyncSender};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use crate::airplay::Activity;
use anyhow::{Context, Result, ensure};
use crossglide_agent::touch;
use tracing::{error, info};

const CHECK_INTERVAL: Duration = Duration::from_secs(3600);
const IDLE_POLL: Duration = Duration::from_secs(2);
const BACKGROUND_RESTART: &str = "CROSSGLIDE_BACKGROUND_RESTART";

struct Preview {
    helper_dir: PathBuf,
    bundle: Option<PathBuf>,
}

impl Preview {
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
}

enum Channel {
    Preview(Preview),
    #[cfg(target_os = "macos")]
    Sparkle(macos::Sparkle),
    #[cfg(windows)]
    Msi,
}

impl Channel {
    fn locate() -> Option<Self> {
        #[cfg(target_os = "macos")]
        if let Some(update) = macos::Sparkle::locate() {
            return Some(Self::Sparkle(update));
        }
        #[cfg(windows)]
        if windows::configured() {
            return windows::installed().then_some(Self::Msi);
        }
        Preview::locate()
            .filter(Preview::enabled)
            .map(Self::Preview)
    }

    fn available(&self) -> bool {
        match self {
            Self::Preview(preview) => preview.enabled(),
            #[cfg(target_os = "macos")]
            Self::Sparkle(_) => true,
            #[cfg(windows)]
            Self::Msi => true,
        }
    }

    fn prepare(&self) -> Result<bool> {
        match self {
            Self::Preview(preview) => preview.check(),
            #[cfg(target_os = "macos")]
            Self::Sparkle(sparkle) => sparkle.prepare(),
            #[cfg(windows)]
            Self::Msi => windows::prepare_latest(),
        }
    }

    fn start_apply(&self) -> Result<Child> {
        let mut command = match self {
            Self::Preview(preview) => preview.command()?,
            #[cfg(target_os = "macos")]
            Self::Sparkle(sparkle) => sparkle.apply_command()?,
            #[cfg(windows)]
            Self::Msi => return windows::start_apply(),
        };
        #[cfg(unix)]
        {
            // A login LaunchAgent can reap children in the exiting tray's process group.
            use std::os::unix::process::CommandExt;
            command.process_group(0);
        }
        Ok(command
            .env(BACKGROUND_RESTART, "1")
            .arg("apply-from-tray")
            .arg(std::process::id().to_string())
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()?)
    }
}

struct Controls {
    automatic: bool,
    manual: bool,
    // Disabling checks also withdraws permission for any in-flight apply.
    generation: u64,
    status: &'static str,
}

impl Controls {
    fn check_due(&mut self, periodic: bool) -> Option<u64> {
        if std::mem::take(&mut self.manual) || (self.automatic && periodic) {
            self.status = "Checking for updates…";
            Some(self.generation)
        } else {
            None
        }
    }
}

pub(super) struct Coordinator {
    controls: Arc<Mutex<Controls>>,
    preference: PathBuf,
    wake: Option<SyncSender<()>>,
    exit: Receiver<()>,
}

impl Coordinator {
    pub(super) fn available(&self) -> bool {
        self.wake.is_some()
    }

    pub(super) fn automatic(&self) -> bool {
        self.available() && self.controls.lock().unwrap().automatic
    }

    pub(super) fn status(&self) -> &'static str {
        self.controls.lock().unwrap().status
    }

    pub(super) fn exit_requested(&self) -> bool {
        self.exit.try_recv().is_ok()
    }

    pub(super) fn set_automatic(&self, enabled: bool) -> Result<()> {
        let wake = self.wake.as_ref().context("no installed updater")?;
        let mut controls = self.controls.lock().unwrap();
        if enabled {
            match fs::remove_file(&self.preference) {
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
                result => result?,
            }
            controls.status = "Automatic updates are on";
        } else {
            fs::write(&self.preference, b"")?;
            controls.generation += 1;
            controls.manual = false;
            controls.status = "Automatic updates are off";
        }
        controls.automatic = enabled;
        let _ = wake.try_send(());
        Ok(())
    }

    pub(super) fn check_now(&self) {
        if let Some(wake) = &self.wake {
            self.controls.lock().unwrap().manual = true;
            let _ = wake.try_send(());
        }
    }
}

// The helper completes its preflight first. A handoff, new receiver session,
// or change of preference during preflight can still cancel the transaction.
fn apply_if_idle(
    channel: &Channel,
    receiver: &Activity,
    controls: &Mutex<Controls>,
    generation: u64,
) -> Result<bool> {
    if !receiver.idle() || !touch::update_idle() {
        return Ok(false);
    }
    let mut child = channel.start_apply()?;
    let result = (|| {
        let mut ready = String::new();
        BufReader::new(child.stdout.take().context("missing helper output")?)
            .read_line(&mut ready)?;
        ensure!(
            ready.trim_end() == "ready",
            "update helper failed its preflight"
        );
        let controls = controls.lock().unwrap();
        if controls.generation != generation || !channel.available() {
            return Ok(false);
        }
        let mut request = child.stdin.take().context("missing helper input")?;
        Ok(receiver
            .commit_if_idle(|| touch::with_idle_update_exit(|| request.write_all(b"apply\n")))?)
    })();
    if !matches!(result, Ok(true)) {
        // EOF cancels the waiting helper.
        drop(child.stdin.take());
        child.wait()?;
    }
    result
}

fn run_worker(
    channel: Channel,
    receiver: Activity,
    controls: Arc<Mutex<Controls>>,
    wake: Receiver<()>,
    exit: mpsc::Sender<()>,
    first_check: Duration,
) {
    let mut next = Instant::now() + first_check;
    let mut staged = None;
    loop {
        let remaining = next.saturating_duration_since(Instant::now());
        let timeout = if staged.is_some() {
            IDLE_POLL
        } else {
            remaining
        };
        if wake.recv_timeout(timeout) == Err(RecvTimeoutError::Disconnected) {
            break;
        }
        let mut state = controls.lock().unwrap();
        if !channel.available() {
            state.manual = false;
            state.status = "Installed updater unavailable";
            staged = None;
            next = Instant::now() + CHECK_INTERVAL;
            continue;
        }
        if staged.is_some_and(|ticket| ticket != state.generation) {
            staged = None;
        }
        if staged.is_some() {
            state.manual = false;
            drop(state);
        } else {
            let due = Instant::now() >= next;
            let check = state.check_due(due);
            drop(state);
            if due || check.is_some() {
                next = Instant::now() + CHECK_INTERVAL;
            }
            let Some(ticket) = check else { continue };
            let result = channel.prepare();
            let mut state = controls.lock().unwrap();
            if state.generation != ticket {
                continue;
            }
            match result {
                Ok(true) => {
                    staged = Some(ticket);
                    state.status = "Update ready — waiting for an idle session";
                    info!("installed update staged");
                }
                Ok(false) => state.status = "Crossglide is up to date",
                Err(e) => {
                    error!("installed update check failed: {e:#}");
                    state.status = "Update check failed — see agent.log";
                }
            }
        }
        if let Some(ticket) = staged {
            match apply_if_idle(&channel, &receiver, &controls, ticket) {
                Ok(true) => {
                    let _ = exit.send(());
                    break;
                }
                Ok(false) => {}
                Err(e) => {
                    error!("cannot apply installed update: {e:#}");
                    controls.lock().unwrap().status = "Update failed — see agent.log";
                    staged = None;
                }
            }
        }
    }
}

pub(super) fn start(receiver: Activity, config_dir: &Path) -> Coordinator {
    let preference = config_dir.join("automatic-updates-disabled");
    // An unreadable preference must not silently re-enable automatic checks.
    let automatic = matches!(preference.try_exists(), Ok(false));
    let (exit, requests) = mpsc::channel();
    let channel = Channel::locate();
    let controls = Arc::new(Mutex::new(Controls {
        automatic,
        manual: false,
        generation: 0,
        status: if channel.is_none() {
            "Installed updater unavailable"
        } else if automatic {
            "Automatic updates are on"
        } else {
            "Automatic updates are off"
        },
    }));
    let wake = channel.and_then(|channel| {
        let (notify, wake) = mpsc::sync_channel(1);
        let controls = Arc::clone(&controls);
        let first_check = if std::env::var_os(BACKGROUND_RESTART).is_some() {
            CHECK_INTERVAL
        } else {
            Duration::from_secs(30)
        };
        match thread::Builder::new()
            .name("installed-update".into())
            .spawn(move || run_worker(channel, receiver, controls, wake, exit, first_check))
        {
            Ok(_) => Some(notify),
            Err(e) => {
                error!("cannot start installed update worker: {e}");
                None
            }
        }
    });
    Coordinator {
        controls,
        preference,
        wake,
        exit: requests,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[cfg(target_os = "linux")]
    #[test]
    fn automatic_worker_rechecks_receiver_before_exit() {
        use crossglide_airplay::SessionState;
        use std::os::unix::fs::PermissionsExt;

        // Committing excludes new input handoffs until the process exits.
        // Exercise this shutdown in a child, just like an installed tray.
        const CHILD: &str = "CROSSGLIDE_TEST_UPDATE_WORKER_CHILD";
        if std::env::var_os(CHILD).is_none() {
            assert!(
                Command::new(std::env::current_exe().unwrap())
                    .args([
                        "--exact",
                        "update::tests::automatic_worker_rechecks_receiver_before_exit"
                    ])
                    .env(CHILD, "1")
                    .status()
                    .unwrap()
                    .success()
            );
            return;
        }
        let dir = tempfile::tempdir().unwrap();
        let helper = dir.path().join("fixture");
        fs::write(
            &helper,
            r#"#!/bin/sh
set -eu
for last; do :; done
if [ "$last" = check ]; then echo checked >> checks; exit 10; fi
if [ ! -e preflight ]; then
    touch preflight
    for i in $(seq 1 250); do
        [ ! -e receiver-connected ] || break
        sleep 0.02
    done
    test -f receiver-connected
fi
echo ready
if read -r answer; then
    echo "$answer" > response
    mv response applied
else
    touch cancelled
fi
"#,
        )
        .unwrap();
        fs::set_permissions(&helper, fs::Permissions::from_mode(0o700)).unwrap();
        fs::write(
            dir.path().join("background-python"),
            helper.to_str().unwrap(),
        )
        .unwrap();
        let wait_for = |name: &str| {
            let deadline = Instant::now() + Duration::from_secs(8);
            while !dir.path().join(name).exists() {
                assert!(Instant::now() < deadline, "timed out waiting for {name}");
                thread::sleep(Duration::from_millis(10));
            }
        };
        let channel = Channel::Preview(Preview {
            helper_dir: dir.path().to_owned(),
            bundle: None,
        });
        let receiver = Activity::default();
        let activity = receiver.clone();
        let controls = Arc::new(Mutex::new(Controls {
            automatic: true,
            manual: false,
            generation: 0,
            status: "",
        }));
        let (_notify, wake) = mpsc::sync_channel(1);
        let (exit, requests) = mpsc::channel();
        let worker = thread::spawn(move || {
            run_worker(channel, receiver, controls, wake, exit, Duration::ZERO);
        });

        wait_for("preflight");
        assert!(activity.observe(SessionState::Connected));
        fs::write(dir.path().join("receiver-connected"), b"").unwrap();
        wait_for("cancelled");
        assert!(requests.try_recv().is_err());
        assert!(!dir.path().join("applied").exists());

        assert!(activity.observe(SessionState::Disconnected));
        requests.recv_timeout(Duration::from_secs(8)).unwrap();
        worker.join().unwrap();
        wait_for("applied");
        assert_eq!(
            fs::read_to_string(dir.path().join("applied")).unwrap(),
            "apply\n"
        );
        assert_eq!(
            fs::read_to_string(dir.path().join("checks")).unwrap(),
            "checked\n"
        );
        assert!(!activity.observe(SessionState::Connected));
        assert!(!touch::update_idle());
    }

    #[cfg(unix)]
    #[test]
    fn helper_preflight_observes_withdrawn_permission_before_committing() {
        use std::os::unix::fs::PermissionsExt;

        let dir = tempfile::tempdir().unwrap();
        let interpreter = dir.path().join("fixture");
        fs::write(&interpreter, "#!/bin/sh\nprintf 'ready\\n'\nif read -r request; then echo \"$request\" > applied; fi\ntouch finished\n").unwrap();
        fs::set_permissions(&interpreter, fs::Permissions::from_mode(0o700)).unwrap();
        fs::write(
            dir.path().join("background-python"),
            interpreter.to_str().unwrap(),
        )
        .unwrap();
        let channel = Channel::Preview(Preview {
            helper_dir: dir.path().to_owned(),
            bundle: None,
        });
        let controls = Mutex::new(Controls {
            automatic: false,
            manual: false,
            generation: 1,
            status: "",
        });

        assert!(!apply_if_idle(&channel, &Activity::default(), &controls, 0).unwrap());
        assert!(dir.path().join("finished").exists());
        assert!(!dir.path().join("applied").exists());
    }

    #[test]
    fn disabled_checks_require_manual_request_and_withdraw_previous_apply() {
        let dir = tempfile::tempdir().unwrap();
        let (wake, _requests) = mpsc::sync_channel(1);
        let mut coordinator = start(Activity::default(), dir.path());
        coordinator.wake = Some(wake);
        let ticket = coordinator
            .controls
            .lock()
            .unwrap()
            .check_due(true)
            .unwrap();
        coordinator.set_automatic(false).unwrap();
        assert!(
            !start(Activity::default(), dir.path())
                .controls
                .lock()
                .unwrap()
                .automatic
        );
        assert!(
            coordinator
                .controls
                .lock()
                .unwrap()
                .check_due(true)
                .is_none()
        );
        coordinator.check_now();
        let mut state = coordinator.controls.lock().unwrap();
        assert_ne!(state.check_due(false).unwrap(), ticket);
        assert_eq!(state.check_due(false), None);
        drop(state);
        coordinator.set_automatic(true).unwrap();
        assert!(!coordinator.preference.exists());
    }
}
