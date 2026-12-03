use std::io;
use std::net::{IpAddr, Ipv4Addr, SocketAddr, UdpSocket};

/// The local adapter that reached a peer and the peer's advertised side-channel address.
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct Route {
    pub address: SocketAddr,
    pub interface: String,
    pub index: u32,
    pub source: Ipv4Addr,
}

impl Route {
    /// Give discovery and each QUIC attempt their own socket on the selected adapter.
    pub fn open_socket(&self) -> io::Result<UdpSocket> {
        let socket = UdpSocket::bind((self.source, 0))?;
        select_interface(socket2::SockRef::from(&socket), self.index)?;
        socket.set_nonblocking(true)?;
        Ok(socket)
    }
}

// Index zero restores the system route after a reply on the shared discovery socket.
pub(super) fn select_interface(socket: socket2::SockRef<'_>, index: u32) -> io::Result<()> {
    #[cfg(target_os = "macos")]
    socket.bind_device_by_index_v4(std::num::NonZeroU32::new(index))?;
    #[cfg(windows)]
    {
        use std::os::windows::io::AsRawSocket;
        use windows_sys::Win32::Networking::WinSock::{
            IP_UNICAST_IF, IPPROTO_IP, SOCKET_ERROR, WSAGetLastError, setsockopt,
        };
        // Winsock takes the IPv4 adapter index in network byte order.
        let index = index.to_be_bytes();
        // SAFETY: the handle belongs to this live socket and index spans four bytes.
        let rc = unsafe {
            setsockopt(
                socket.as_raw_socket() as _,
                IPPROTO_IP,
                IP_UNICAST_IF,
                index.as_ptr(),
                index.len() as i32,
            )
        };
        if rc == SOCKET_ERROR {
            return Err(io::Error::from_raw_os_error(unsafe { WSAGetLastError() }));
        }
    }
    #[cfg(not(any(target_os = "macos", windows)))]
    let _ = (socket, index);
    Ok(())
}

#[derive(Clone, Debug)]
pub(super) struct Network {
    pub route: Route,
    pub mask: u32,
}

impl Network {
    pub fn contains(&self, addr: IpAddr) -> bool {
        let IpAddr::V4(ip) = addr else { return false };
        self.route.source.to_bits() & self.mask == ip.to_bits() & self.mask
    }
}

pub(super) fn networks(port: u16) -> io::Result<Vec<Network>> {
    Ok(if_addrs::get_if_addrs()?
        .into_iter()
        .filter_map(|interface| {
            if !interface.is_oper_up() || interface.is_loopback() || interface.is_p2p() {
                return None;
            }
            let if_addrs::IfAddr::V4(v4) = interface.addr else {
                return None;
            };
            if !(1..=30).contains(&v4.prefixlen) || v4.ip.is_unspecified() {
                return None;
            }
            let mask = u32::MAX << (32 - v4.prefixlen);
            let broadcast = Ipv4Addr::from_bits(v4.ip.to_bits() | !mask);
            let index = interface.index.filter(|index| *index != 0)?;
            Some(Network {
                route: Route {
                    address: (broadcast, port).into(),
                    interface: interface.name,
                    index,
                    source: v4.ip,
                },
                mask,
            })
        })
        .collect())
}
