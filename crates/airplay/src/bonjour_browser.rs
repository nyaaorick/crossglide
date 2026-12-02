//! Observe the live regression through the system DNS-SD client on a LAN interface.
use anyhow::{Context, Result};
use std::io::{BufRead, BufReader};
use std::process::{Child, Command, Stdio};
use std::sync::mpsc::{Receiver, channel};
use std::time::{Duration, Instant};

struct Query {
    child: Child,
    lines: Receiver<String>,
}

impl Query {
    fn start(interface: &str, args: &[&str]) -> Result<Self> {
        let mut child = Command::new("/usr/bin/dns-sd")
            .args(["-i", interface])
            .args(args)
            .stdout(Stdio::piped())
            .spawn()?;
        let stdout = child.stdout.take().unwrap();
        let (tx, lines) = channel();
        std::thread::spawn(move || {
            for line in BufReader::new(stdout).lines().map_while(Result::ok) {
                if tx.send(line).is_err() {
                    break;
                }
            }
        });
        Ok(Self { child, lines })
    }

    fn wait(&self, predicate: impl Fn(&str) -> bool) -> Result<()> {
        let deadline = Instant::now() + Duration::from_secs(15);
        loop {
            let line = self
                .lines
                .recv_timeout(deadline.saturating_duration_since(Instant::now()))?;
            if predicate(&line) {
                return Ok(());
            }
        }
    }
}

impl Drop for Query {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

pub(super) struct Browser {
    interface: String,
    browse: Query,
}

impl Browser {
    pub(super) fn new() -> Result<Self> {
        let interface = if_addrs::get_if_addrs()?
            .into_iter()
            .find(|i| i.is_oper_up() && !i.is_loopback() && !i.is_p2p() && i.ip().is_ipv4())
            .context("test requires an active IPv4 LAN interface")?
            .name;
        let browse = Query::start(&interface, &["-B", "_airplay._tcp", "local."])?;
        Ok(Self { interface, browse })
    }

    pub(super) fn resolved(&self, id: &str, port: u16) -> Result<()> {
        self.browse
            .wait(|line| line.contains(" Add ") && line.ends_with(" Crossglide"))?;
        let lookup = Query::start(
            &self.interface,
            &["-L", "Crossglide", "_airplay._tcp", "local."],
        )?;
        lookup.wait(|line| line.contains(&format!(":{port} (interface ")))?;
        lookup
            .wait(|line| line.contains(&format!("deviceid={id}")) && line.contains("features=0x0"))
    }

    pub(super) fn removed(&self) -> Result<()> {
        self.browse
            .wait(|line| line.contains(" Rmv ") && line.ends_with(" Crossglide"))
    }
}
