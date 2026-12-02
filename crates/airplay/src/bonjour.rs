//! macOS Bonjour registration through the system's dns_sd.h API.
use anyhow::{Context, Result, ensure};
use std::cell::Cell;
use std::collections::BTreeSet;
use std::ffi::{c_char, c_void};
use std::os::fd::{AsRawFd, RawFd};
use std::ptr;
use std::time::Duration;
use tokio::io::unix::AsyncFd;

type ServiceRef = *mut c_void;
type Reply =
    extern "C" fn(ServiceRef, u32, i32, *const c_char, *const c_char, *const c_char, *mut c_void);

#[link(name = "System")]
unsafe extern "C" {
    fn DNSServiceRegister(
        service: *mut ServiceRef,
        flags: u32,
        interface: u32,
        name: *const c_char,
        regtype: *const c_char,
        domain: *const c_char,
        host: *const c_char,
        port: u16,
        txt_len: u16,
        txt: *const c_void,
        reply: Reply,
        context: *mut c_void,
    ) -> i32;
    fn DNSServiceProcessResult(service: ServiceRef) -> i32;
    fn DNSServiceRefSockFD(service: ServiceRef) -> RawFd;
    fn DNSServiceRefDeallocate(service: ServiceRef);
}

struct Registration {
    service: ServiceRef,
    result: Box<Cell<Option<i32>>>,
}

// Each reference has one owner. Callbacks run synchronously inside ProcessResult.
unsafe impl Send for Registration {}

impl Drop for Registration {
    fn drop(&mut self) {
        // The callback context remains valid until the reference is deallocated.
        unsafe { DNSServiceRefDeallocate(self.service) };
    }
}

impl AsRawFd for Registration {
    fn as_raw_fd(&self) -> RawFd {
        unsafe { DNSServiceRefSockFD(self.service) }
    }
}

extern "C" fn registered(
    _: ServiceRef,
    _: u32,
    error: i32,
    _: *const c_char,
    _: *const c_char,
    _: *const c_char,
    context: *mut c_void,
) {
    // DNSServiceRegister receives the address of Registration's boxed result.
    unsafe { &*context.cast::<Cell<Option<i32>>>() }.set(Some(error));
}

impl Registration {
    async fn new(interface: u32, port: u16, txt: &[u8]) -> Result<Self> {
        let result = Box::new(Cell::new(None::<i32>));
        let mut service = ptr::null_mut();
        const NO_AUTO_RENAME: u32 = 0x8;
        // Bonjour copies the strings and TXT data. A null host selects the Mac's LAN hostname.
        let status = unsafe {
            DNSServiceRegister(
                &mut service,
                NO_AUTO_RENAME,
                interface,
                c"Crossglide".as_ptr(),
                c"_airplay._tcp".as_ptr(),
                c"local.".as_ptr(),
                ptr::null(),
                port.to_be(),
                u16::try_from(txt.len())?,
                txt.as_ptr().cast(),
                registered,
                ptr::from_ref(result.as_ref()).cast_mut().cast(),
            )
        };
        ensure!(
            status == 0,
            "Bonjour registration on interface {interface} failed ({status})"
        );
        // The registration owns the same IPC socket until Drop. Only Tokio watches it.
        let fd = unsafe { AsyncFd::register(Self { service, result }) }
            .map_err(|error| error.into_parts().1)?;
        loop {
            let mut ready = fd.readable().await?;
            let status = unsafe { DNSServiceProcessResult(fd.get_ref().service) };
            ensure!(status == 0, "Bonjour IPC failed ({status})");
            if let Some(status) = fd.get_ref().result.get() {
                ensure!(
                    status == 0,
                    "Bonjour rejected the registration on interface {interface} ({status})"
                );
                return Ok(fd.into_inner());
            }
            ready.clear_ready();
        }
    }
}

pub(super) struct Publisher(Vec<Registration>);

impl Publisher {
    pub(super) async fn register(id: &str, port: u16) -> Result<Self> {
        let interfaces: BTreeSet<_> = if_addrs::get_if_addrs()?
            .into_iter()
            .filter(|i| i.is_oper_up() && !i.is_loopback() && !i.is_p2p() && i.ip().is_ipv4())
            .filter_map(|i| i.index.filter(|idx| *idx != 0))
            .collect();
        ensure!(
            !interfaces.is_empty(),
            "no active IPv4 LAN interface for Bonjour"
        );

        let mut txt = Vec::new();
        for field in [format!("deviceid={id}"), "features=0x0".to_owned()] {
            txt.push(u8::try_from(field.len())?);
            txt.extend_from_slice(field.as_bytes());
        }
        let mut publisher = Self(Vec::new());
        for interface in interfaces {
            let registration = tokio::time::timeout(
                Duration::from_secs(10),
                Registration::new(interface, port, &txt),
            )
            .await
            .context("timed out waiting for LAN Bonjour registration")??;
            publisher.0.push(registration);
        }
        Ok(publisher)
    }

    pub(super) fn withdraw(self) -> Result<()> {
        drop(self);
        Ok(())
    }
}
