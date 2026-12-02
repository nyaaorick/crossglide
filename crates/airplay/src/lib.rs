//! Opt-in AirPlay discovery. An accepted TCP connection is the boundary for future pairing.
use anyhow::{Context, Result, bail, ensure};
use mdns_sd::{DaemonEvent, IfKind, ServiceDaemon, ServiceInfo};
use std::fs::{self, File};
use std::io::Write;
use std::net::{Ipv4Addr, SocketAddr};
#[cfg(unix)]
use std::os::unix::fs::DirBuilderExt;
use std::path::Path;
use std::time::Duration;
use tempfile::NamedTempFile;
use tokio::net::{TcpListener, TcpStream};

const SERVICE: &str = "_airplay._tcp.local.";
const NAME: &str = "Crossglide";
const CLEANUP_TIMEOUT: Duration = Duration::from_secs(3);

#[derive(Default)]
pub struct Receiver {
    running: Option<Running>,
}

struct Running {
    listener: TcpListener,
    publisher: ServiceDaemon,
    fullname: String,
    _lock: File,
}

impl Running {
    fn withdraw(&self) -> Result<()> {
        self.publisher
            .unregister(&self.fullname)?
            .recv_timeout(CLEANUP_TIMEOUT)?;
        Ok(())
    }
}

impl Drop for Running {
    fn drop(&mut self) {
        // shutdown also sends goodbyes for any service still registered on rollback.
        if let Ok(done) = self.publisher.shutdown() {
            let _ = done.recv_timeout(CLEANUP_TIMEOUT);
        }
    }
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
        lock.try_lock().context("接收端状态目录已被占用")?;
        let id = device_id(state_dir)?;
        let listener = TcpListener::bind((Ipv4Addr::UNSPECIFIED, 0)).await?;
        let port = listener.local_addr()?.port();
        let hostname = format!("crossglide-{}.local.", id.replace(':', ""));
        let txt = [("deviceid", id.as_str()), ("features", "0x0")];
        let service =
            ServiceInfo::new(SERVICE, NAME, &hostname, "", port, &txt[..])?.enable_addr_auto();
        let running = Running {
            listener,
            fullname: service.get_fullname().to_owned(),
            publisher: ServiceDaemon::new()?,
            _lock: lock,
        };
        running.publisher.disable_interface(IfKind::IPv6)?;
        let monitor = running.publisher.monitor()?;
        running.publisher.register(service)?;
        tokio::time::timeout(Duration::from_secs(10), async {
            loop {
                match monitor.recv_async().await? {
                    DaemonEvent::Announce(_, _) => return Ok(()),
                    DaemonEvent::Error(error) => bail!(error),
                    _ => (),
                }
            }
        })
        .await
        .context("等待 Bonjour 发布超时")??;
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
            .context("接收端未启动")?
            .listener
            .accept()
            .await?)
    }

    pub fn stop(&mut self) -> Result<()> {
        if let Some(running) = self.running.take() {
            running.withdraw()?;
        }
        Ok(())
    }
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
    ensure!(bytes.len() == 6, "接收端设备标识长度错误");
    Ok(bytes
        .iter()
        .map(|b| format!("{b:02X}"))
        .collect::<Vec<_>>()
        .join(":"))
}

#[cfg(test)]
mod tests {
    use super::*;
    use mdns_sd::ServiceEvent;
    use std::time::Instant;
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
            assert!(err.to_string().contains("设备标识长度错误"));
            assert_eq!(receiver.port()?, None);
            receiver.stop()?;
        }
        Ok(())
    }

    fn wait_for(
        events: &mdns_sd::Receiver<ServiceEvent>,
        mut matches: impl FnMut(ServiceEvent) -> bool,
    ) -> Result<()> {
        let deadline = Instant::now() + Duration::from_secs(15);
        loop {
            if matches(events.recv_deadline(deadline)?) {
                return Ok(());
            }
        }
    }

    #[tokio::test]
    #[ignore = "requires local multicast"]
    async fn live_restart() -> Result<()> {
        let dir = tempdir()?;
        let id = device_id(dir.path())?;
        let browser = ServiceDaemon::new()?;
        let events = browser.browse(SERVICE)?;
        let mut receiver = Receiver::default();
        let mut fullname = String::new();
        let mut failed_port = 0;
        let err = receiver
            .start_checked(dir.path(), |port| {
                wait_for(&events, |event| match event {
                    ServiceEvent::ServiceResolved(info)
                        if info.get_property_val_str("deviceid") == Some(&id)
                            && info.get_port() == port =>
                    {
                        fullname = info.get_fullname().to_owned();
                        true
                    }
                    _ => false,
                })?;
                failed_port = port;
                bail!("injected after resolution")
            })
            .await
            .unwrap_err();
        assert_eq!(err.to_string(), "injected after resolution");
        let removed =
            |event| matches!(event, ServiceEvent::ServiceRemoved(_, name) if name == fullname);
        wait_for(&events, removed)?;
        std::net::TcpListener::bind((Ipv4Addr::UNSPECIFIED, failed_port))?;
        assert_eq!(receiver.port()?, None);

        for _ in 0..2 {
            let port = receiver.start(dir.path()).await?;
            assert_eq!(receiver.start(dir.path()).await?, port);
            assert!(Receiver::default().start(dir.path()).await.is_err());
            wait_for(&events, |event| {
                matches!(event, ServiceEvent::ServiceResolved(info)
                if info.get_fullname() == fullname && info.get_property_val_str("deviceid") == Some(&id)
                && info.get_property_val_str("features") == Some("0x0") && info.get_port() == port)
            })?;
            let client = TcpStream::connect((Ipv4Addr::LOCALHOST, port)).await?;
            let (stream, peer) = receiver.accept().await?;
            assert_eq!(peer, client.local_addr()?);
            drop(client);
            drop(stream);
            receiver.stop()?;
            receiver.stop()?;
            wait_for(&events, removed)?;
            std::net::TcpListener::bind((Ipv4Addr::UNSPECIFIED, port))?;
        }
        browser.shutdown()?.recv_timeout(CLEANUP_TIMEOUT)?;
        Ok(())
    }
}
