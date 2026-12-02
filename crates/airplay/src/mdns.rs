use super::{CLEANUP_TIMEOUT, SERVICE};
use anyhow::{Context, Result, bail};
use mdns_sd::{DaemonEvent, IfKind, ServiceDaemon, ServiceInfo};
use std::time::Duration;

pub(super) struct Publisher {
    publisher: ServiceDaemon,
    fullname: String,
}

impl Publisher {
    pub(super) fn withdraw(self) -> Result<()> {
        self.publisher
            .unregister(&self.fullname)?
            .recv_timeout(CLEANUP_TIMEOUT)?;
        Ok(())
    }
}

impl Drop for Publisher {
    fn drop(&mut self) {
        // shutdown also sends goodbyes for any service still registered on rollback.
        if let Ok(done) = self.publisher.shutdown() {
            let _ = done.recv_timeout(CLEANUP_TIMEOUT);
        }
    }
}

impl Publisher {
    pub(super) async fn register(id: &str, port: u16) -> Result<Self> {
        let hostname = format!("crossglide-{}.local.", id.replace(':', ""));
        let txt = [("deviceid", id), ("features", "0x0")];
        let service = ServiceInfo::new(SERVICE, "Crossglide", &hostname, "", port, &txt[..])?
            .enable_addr_auto();
        let running = Self {
            fullname: service.get_fullname().to_owned(),
            publisher: ServiceDaemon::new()?,
        };
        running
            .publisher
            .disable_interface(vec![IfKind::IPv6, IfKind::LoopbackV4])?;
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
        .context("timed out waiting for a LAN Bonjour announcement")??;
        Ok(running)
    }
}
