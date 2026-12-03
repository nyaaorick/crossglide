//! Opt-in AirPlay mirroring and standalone discovery diagnostics.
mod mirroring;
pub use mirroring::{Mirroring, PairingCode, SessionState};
mod command;
pub use command::{default_state_dir, run_command};

use anyhow::{Context, Result, ensure};
#[cfg(target_os = "macos")]
#[path = "bonjour.rs"]
mod publication;
#[cfg(not(target_os = "macos"))]
#[path = "mdns.rs"]
mod publication;
use publication::Publisher;
use std::fs::{self, File};
use std::io::Write;
use std::net::{Ipv4Addr, SocketAddr};
#[cfg(unix)]
use std::os::unix::fs::DirBuilderExt;
use std::path::Path;
#[cfg(not(target_os = "macos"))]
use std::time::Duration;
use tempfile::NamedTempFile;
use tokio::net::{TcpListener, TcpStream};

#[cfg(not(target_os = "macos"))]
const SERVICE: &str = "_airplay._tcp.local.";
#[cfg(not(target_os = "macos"))]
const CLEANUP_TIMEOUT: Duration = Duration::from_secs(3);

#[derive(Default)]
pub struct Receiver {
    running: Option<Running>,
}

struct Running {
    listener: TcpListener,
    publisher: Publisher,
    _lock: File,
}

impl Receiver {
    /// Wait for an announcement on an IPv4 interface before reporting readiness.
    pub async fn start(&mut self, state_dir: &Path) -> Result<u16> {
        self.start_checked(state_dir, |_| Ok(())).await
    }

    async fn start_checked(
        &mut self,
        state_dir: &Path,
        check: impl FnOnce(u16) -> Result<()>,
    ) -> Result<u16> {
        if let Some(port) = self.port()? {
            return Ok(port);
        }
        let lock = lock_directory(state_dir)?;
        let id = device_id(state_dir)?;
        let listener = TcpListener::bind((Ipv4Addr::UNSPECIFIED, 0)).await?;
        let port = listener.local_addr()?.port();
        let publisher = Publisher::register(&id, port).await?;
        let running = Running {
            listener,
            publisher,
            _lock: lock,
        };
        check(port)?;
        self.running = Some(running);
        Ok(port)
    }

    pub fn port(&self) -> Result<Option<u16>> {
        self.running
            .as_ref()
            .map(|r| Ok(r.listener.local_addr()?.port()))
            .transpose()
    }

    pub async fn accept(&self) -> Result<(TcpStream, SocketAddr)> {
        Ok(self
            .running
            .as_ref()
            .context("receiver is inactive")?
            .listener
            .accept()
            .await?)
    }

    pub fn stop(&mut self) -> Result<()> {
        if let Some(running) = self.running.take() {
            running.publisher.withdraw()?;
        }
        Ok(())
    }
}

fn lock_directory(state_dir: &Path) -> Result<File> {
    let mut directory = fs::DirBuilder::new();
    directory.recursive(true);
    #[cfg(unix)]
    directory.mode(0o700);
    directory.create(state_dir)?;
    let lock = File::options()
        .write(true)
        .create(true)
        .truncate(false)
        .open(state_dir.join("receiver.lock"))?;
    lock.try_lock()
        .context("receiver state directory is in use")?;
    Ok(lock)
}

fn device_id(dir: &Path) -> Result<String> {
    let path = dir.join("device-id");
    if !path.try_exists()? {
        let mut bytes = [0; 6];
        getrandom::fill(&mut bytes)?;
        bytes[0] = (bytes[0] | 2) & !1;
        let mut file = NamedTempFile::new_in(dir)?;
        file.write_all(&bytes)?;
        file.persist_noclobber(&path)?;
    }
    let bytes = fs::read(path)?;
    ensure!(bytes.len() == 6, "invalid device ID length");
    Ok(bytes
        .iter()
        .map(|b| format!("{b:02X}"))
        .collect::<Vec<_>>()
        .join(":"))
}

#[cfg(test)]
#[cfg_attr(target_os = "macos", path = "bonjour_browser.rs")]
#[cfg_attr(not(target_os = "macos"), path = "mdns_browser.rs")]
mod test_browser;

#[cfg(test)]
mod tests {
    use super::test_browser::Browser;
    use super::*;
    use tempfile::tempdir;

    #[test]
    fn state_directory_identifies_one_device() -> Result<()> {
        let first = tempdir()?;
        let other = tempdir()?;
        let id = device_id(first.path())?;
        assert_eq!(device_id(first.path())?, id);
        assert_ne!(device_id(other.path())?, id);
        assert_eq!(fs::read(first.path().join("device-id"))?[0] & 3, 2);
        Ok(())
    }

    #[tokio::test]
    async fn invalid_identity_releases_state_for_retry() -> Result<()> {
        let dir = tempdir()?;
        let mut receiver = Receiver::default();
        assert_eq!(receiver.port()?, None);
        assert!(receiver.accept().await.is_err());
        fs::write(dir.path().join("device-id"), [])?;
        for _ in 0..2 {
            let err = receiver.start(dir.path()).await.unwrap_err();
            assert!(err.to_string().contains("invalid device ID length"));
            assert_eq!(receiver.port()?, None);
            receiver.stop()?;
        }
        Ok(())
    }

    #[tokio::test]
    #[ignore = "requires local multicast"]
    async fn live_restart() -> Result<()> {
        let dir = tempdir()?;
        let id = device_id(dir.path())?;
        let browser = Browser::new()?;
        let mut receiver = Receiver::default();
        let mut failed_port = 0;
        let err = receiver
            .start_checked(dir.path(), |port| {
                browser.resolved(&id, port)?;
                failed_port = port;
                anyhow::bail!("injected after resolution")
            })
            .await
            .unwrap_err();
        assert_eq!(err.to_string(), "injected after resolution");
        browser.removed()?;
        std::net::TcpListener::bind((Ipv4Addr::UNSPECIFIED, failed_port))?;
        assert_eq!(receiver.port()?, None);

        for _ in 0..2 {
            let port = receiver.start(dir.path()).await?;
            assert_eq!(receiver.start(dir.path()).await?, port);
            assert!(Receiver::default().start(dir.path()).await.is_err());
            browser.resolved(&id, port)?;
            let client = TcpStream::connect((Ipv4Addr::LOCALHOST, port)).await?;
            let (stream, peer) = receiver.accept().await?;
            assert_eq!(peer, client.local_addr()?);
            drop(client);
            drop(stream);
            receiver.stop()?;
            receiver.stop()?;
            browser.removed()?;
            std::net::TcpListener::bind((Ipv4Addr::UNSPECIFIED, port))?;
        }
        Ok(())
    }
}
