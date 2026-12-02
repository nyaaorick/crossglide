use super::{CLEANUP_TIMEOUT, SERVICE};
use anyhow::Result;
use mdns_sd::{IfKind, ServiceDaemon, ServiceEvent};
use std::time::{Duration, Instant};

pub(super) struct Browser {
    daemon: ServiceDaemon,
    events: mdns_sd::Receiver<ServiceEvent>,
}

impl Browser {
    pub(super) fn new() -> Result<Self> {
        let daemon = ServiceDaemon::new()?;
        daemon.disable_interface(vec![IfKind::LoopbackV4, IfKind::IPv6])?;
        let events = daemon.browse(SERVICE)?;
        Ok(Self { daemon, events })
    }

    fn wait_for(&self, mut matches: impl FnMut(ServiceEvent) -> bool) -> Result<()> {
        let deadline = Instant::now() + Duration::from_secs(15);
        loop {
            if matches(self.events.recv_deadline(deadline)?) {
                return Ok(());
            }
        }
    }

    pub(super) fn resolved(&self, id: &str, port: u16) -> Result<()> {
        self.wait_for(|event| {
            matches!(event, ServiceEvent::ServiceResolved(info)
            if info.get_fullname() == "Crossglide._airplay._tcp.local."
            && info.get_property_val_str("deviceid") == Some(id)
            && info.get_property_val_str("features") == Some("0x0") && info.get_port() == port)
        })
    }

    pub(super) fn removed(&self) -> Result<()> {
        self.wait_for(|event| {
            matches!(event, ServiceEvent::ServiceRemoved(_, name)
            if name == "Crossglide._airplay._tcp.local.")
        })
    }
}

impl Drop for Browser {
    fn drop(&mut self) {
        if let Ok(done) = self.daemon.shutdown() {
            let _ = done.recv_timeout(CLEANUP_TIMEOUT);
        }
    }
}
