//! Supervise the separately installed UxPlay receiver. It owns both the AirPlay
//! sockets and the GStreamer window for the lifetime of the child.
use crate::lock_directory;
use anyhow::{Context, Result, bail, ensure};
use std::collections::HashSet;
use std::ffi::OsString;
use std::fmt;
use std::fs::File;
use std::path::Path;
use std::process::Stdio;
use std::time::Duration;
use tempfile::NamedTempFile;
use tokio::io::{AsyncBufReadExt, BufReader};
use tokio::process::{Child, ChildStdout, Command};
use tokio::time::{Instant, timeout_at};

#[derive(Clone, Copy, PartialEq, Eq)]
pub struct PairingCode([u8; 4]);

impl PairingCode {
    /// For display to the local operator while the sender is prompting.
    pub fn as_str(&self) -> &str {
        std::str::from_utf8(&self.0).expect("validated ASCII digits")
    }
}

impl fmt::Debug for PairingCode {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("[redacted]")
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum SessionState {
    /// The backend opened its server socket.
    Ready,
    /// A sender opened a control connection.
    Connected,
    Pairing(PairingCode),
    Authorized,
    /// The backend received its first decrypted packet for the video pipeline.
    Video,
    Disconnected,
}

#[derive(Default)]
struct Session {
    sockets: HashSet<i32>,
    state: Option<SessionState>,
}

impl Session {
    fn observe(&mut self, line: &str) -> Option<SessionState> {
        let state = if line == "Initialized server socket(s)" {
            SessionState::Ready
        } else if let Some(socket) = line
            .strip_prefix("Accepted IPv4 client on socket ")
            .or_else(|| line.strip_prefix("Accepted IPv6 client on socket "))
        {
            let (socket, port) = socket.split_once(", port ")?;
            port.parse::<u16>().ok()?;
            if !self.sockets.insert(socket.parse().ok()?) || self.sockets.len() != 1 {
                return None;
            }
            SessionState::Connected
        } else if let Some(socket) = line.strip_prefix("Connection closed on socket ") {
            if !self.sockets.remove(&socket.parse::<i32>().ok()?) || !self.sockets.is_empty() {
                return None;
            }
            SessionState::Disconnected
        } else if self.sockets.is_empty() {
            return None;
        } else if line == "Client authentication success" {
            SessionState::Authorized
        } else if line == "Begin streaming to GStreamer video pipeline"
            && self.state == Some(SessionState::Authorized)
        {
            SessionState::Video
        } else {
            let digits = line
                .strip_prefix("*** CLIENT MUST NOW ENTER PIN = \"")?
                .strip_suffix("\" AS AIRPLAY PASSWORD")?;
            let digits: [u8; 4] = digits.as_bytes().try_into().ok()?;
            if !digits.iter().all(u8::is_ascii_digit) {
                return None;
            }
            SessionState::Pairing(PairingCode(digits))
        };
        if self.state == Some(state) {
            return None;
        }
        self.state = Some(state);
        Some(state)
    }
}

pub struct Mirroring {
    child: Child,
    output: BufReader<ChildStdout>,
    session: Session,
    line: Vec<u8>,
    oversized: bool,
    startup_deadline: Instant,
    _config: NamedTempFile,
    _lock: File,
}

impl Mirroring {
    pub fn start(dir: &Path) -> Result<Self> {
        Self::start_with_fullscreen(dir, false)
    }

    pub fn start_with_fullscreen(dir: &Path, fullscreen: bool) -> Result<Self> {
        let program = std::env::var_os("CROSSGLIDE_UXPLAY");
        if let Some(path) = program.as_ref() {
            ensure!(
                Path::new(path).is_absolute(),
                "CROSSGLIDE_UXPLAY must be an absolute executable path"
            );
        }
        Self::launch(dir, program.unwrap_or_else(|| "uxplay".into()), fullscreen)
    }

    fn launch(dir: &Path, program: OsString, fullscreen: bool) -> Result<Self> {
        let lock = lock_directory(dir)?;
        let dir = dir.canonicalize()?;
        // Ignore personal uxplayrc options (including dumps, static passwords
        // and fixed ports). UxPlay reads -rc before its command-line options.
        let config = NamedTempFile::new_in(&dir)?;
        let mut cmd = Command::new(program);
        cmd.arg("-rc")
            .arg(config.path())
            .args(["-n", "Crossglide", "-nh", "-pw", "-as", "0"])
            .current_dir(&dir)
            .stdin(Stdio::null())
            .stderr(Stdio::null())
            .kill_on_drop(true);
        #[cfg(windows)]
        // Selecting the sink explicitly also enables Alt+Enter in windowed mode.
        // Close the window after a lost sender's feedback timeout.
        cmd.args(["-vs", "d3d11videosink", "-nofreeze"]);
        if fullscreen {
            cmd.arg("-fs");
        }
        #[cfg(unix)]
        let output = {
            // UxPlay uses C stdio. A private terminal makes each status/PIN
            // available immediately even when Crossglide itself has no tty.
            let terminal = nix::pty::openpty(None, None)?;
            // The cloned descriptors are close-on-exec.
            cmd.stdout(terminal.slave.try_clone()?).process_group(0);
            ChildStdout::from_std(terminal.master.try_clone()?.into())?
        };
        #[cfg(windows)]
        cmd.stdout(Stdio::piped()).creation_flags(0x08000000); // CREATE_NO_WINDOW
        #[allow(unused_mut)]
        let mut child = cmd
            .spawn()
            .context("could not launch UxPlay (install UxPlay 1.73.6 or set CROSSGLIDE_UXPLAY)")?;
        #[cfg(windows)]
        let output = child.stdout.take().context("missing UxPlay output pipe")?;
        Ok(Self {
            child,
            output: BufReader::new(output),
            session: Session::default(),
            line: Vec::new(),
            oversized: false,
            startup_deadline: Instant::now() + Duration::from_secs(20),
            _config: config,
            _lock: lock,
        })
    }

    pub async fn next_state(&mut self) -> Result<SessionState> {
        loop {
            // Read bounded lines as bytes. Device names and backend diagnostics
            // may be arbitrarily long or non-UTF8. Never forward raw output.
            let read = self.output.fill_buf();
            let bytes = if self.session.state.is_none() {
                timeout_at(self.startup_deadline, read)
                    .await
                    .context("UxPlay startup timed out; check GStreamer and DNS-SD")?
            } else {
                read.await
            };
            let bytes = match bytes {
                Ok([]) | Err(_) => {
                    let status = self.child.try_wait()?;
                    bail!(
                        "UxPlay output closed (status {status:?}); check UxPlay 1.73.6, GStreamer and DNS-SD"
                    );
                }
                Ok(bytes) => bytes,
            };
            let end = bytes.iter().position(|&b| b == b'\n');
            let len = end.unwrap_or(bytes.len());
            if self.line.len() + len > 512 {
                self.oversized = true;
            }
            if !self.oversized {
                self.line.extend_from_slice(&bytes[..len]);
            }
            self.output.consume(len + usize::from(end.is_some()));
            if end.is_some() {
                let state = if self.oversized {
                    None
                } else {
                    std::str::from_utf8(&self.line)
                        .ok()
                        .and_then(|s| self.session.observe(s.trim_end_matches('\r')))
                };
                self.line.clear();
                self.oversized = false;
                if let Some(state) = state {
                    return Ok(state);
                }
            }
        }
    }

    pub async fn stop(mut self) -> Result<()> {
        if self.child.try_wait()?.is_none() {
            #[cfg(unix)]
            if let Some(pid) = self.child.id() {
                use nix::{
                    sys::signal::{Signal, kill},
                    unistd::Pid,
                };
                if kill(Pid::from_raw(pid as i32), Signal::SIGTERM).is_ok()
                    && matches!(
                        tokio::time::timeout(Duration::from_secs(2), self.child.wait()).await,
                        Ok(Ok(_))
                    )
                {
                    return Ok(());
                }
            }
            self.child.kill().await.context("could not stop UxPlay")?;
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[cfg(unix)]
    #[tokio::test]
    async fn restart_in_either_display_mode_after_receiver_exit() -> Result<()> {
        use std::{fs, os::unix::fs::PermissionsExt};

        let dir = tempfile::tempdir()?;
        let program = dir.path().join("receiver fixture");
        fs::write(
            &program,
            r#"#!/bin/sh
printf '%s\n' "$@" > launch-args
echo 'Initialized server socket(s)'
if [ -e stay-open ]; then exec sleep 60; fi
"#,
        )?;
        fs::set_permissions(&program, fs::Permissions::from_mode(0o700))?;
        for fullscreen in [false, true] {
            if fullscreen {
                fs::write(dir.path().join("stay-open"), "")?;
            }
            let mut receiver = Mirroring::launch(dir.path(), program.clone().into(), fullscreen)?;
            assert_eq!(receiver.next_state().await?, SessionState::Ready);
            let args = fs::read_to_string(dir.path().join("launch-args"))?;
            assert!(args.lines().any(|arg| arg == "-pw"));
            assert_eq!(args.lines().any(|arg| arg == "-fs"), fullscreen);
            if !fullscreen {
                assert!(receiver.next_state().await.is_err());
            }
            receiver.stop().await?;
        }
        // Both an unexpected exit and an explicit stop release the receiver lock.
        let _lock = lock_directory(dir.path())?;
        Ok(())
    }

    #[test]
    fn session_requires_new_authorization_after_disconnect() {
        use SessionState::*;
        let mut session = Session::default();
        let accept = "Accepted IPv4 client on socket 6, port 54321";
        let close = "Connection closed on socket 6";
        let video = "Begin streaming to GStreamer video pipeline";
        assert_eq!(session.observe("Initialized server socket(s)"), Some(Ready));
        assert_eq!(session.observe(accept), Some(Connected));
        let prompt =
            session.observe("*** CLIENT MUST NOW ENTER PIN = \"0123\" AS AIRPLAY PASSWORD");
        let Some(Pairing(code)) = prompt else {
            panic!("expected a pairing prompt")
        };
        assert_eq!(code.as_str(), "0123");
        assert!(!format!("{prompt:?}").contains(code.as_str()));
        assert_eq!(session.observe("Client authentication failure"), None);
        assert_eq!(session.observe(video), None);
        assert_eq!(session.observe(close), Some(Disconnected));
        for _ in 0..2 {
            assert_eq!(session.observe(accept), Some(Connected));
            assert_eq!(session.observe(video), None);
            assert_eq!(
                session.observe("Client authentication success"),
                Some(Authorized)
            );
            assert_eq!(session.observe(video), Some(Video));
            assert_eq!(
                session.observe("Accepted IPv6 client on socket 7, port 54321"),
                None
            );
            assert_eq!(session.observe("Connection closed on socket 7"), None);
            assert_eq!(session.observe(close), Some(Disconnected));
        }
    }
}
