//! Version 1 fingerprint probes and the optional directory messages on the same UDP port.

use crate::config::Role;
use crate::identity::Fingerprint;

const HEADER: &[u8; 5] = b"CGLD\x01";
pub(super) const MAX_PACKET: usize = 512;

#[derive(Clone, Debug, PartialEq)]
pub(super) enum Message {
    Probe(Fingerprint),
    Answer(Fingerprint, u16),
    Browse(Fingerprint),
    Service {
        identity: Fingerprint,
        port: u16,
        role: Role,
        name: String,
        platform: String,
    },
}

impl Message {
    pub(super) fn encode(&self) -> Vec<u8> {
        let mut out = HEADER.to_vec();
        let (kind, identity) = match self {
            Self::Probe(id) => (0, id),
            Self::Answer(id, _) => (1, id),
            Self::Browse(id) => (2, id),
            Self::Service { identity, .. } => (3, identity),
        };
        out.push(kind);
        out.extend_from_slice(identity.as_bytes());
        match self {
            Self::Answer(_, port) => out.extend_from_slice(&port.to_be_bytes()),
            Self::Service {
                port,
                role,
                name,
                platform,
                ..
            } => {
                out.extend_from_slice(&port.to_be_bytes());
                out.push(u8::from(*role == Role::Connect));
                for field in [name, platform] {
                    let field = &field[..field.floor_char_boundary(field.len().min(200))];
                    out.push(field.len() as u8);
                    out.extend_from_slice(field.as_bytes());
                }
            }
            _ => {}
        }
        out
    }

    pub(super) fn decode(bytes: &[u8]) -> Option<Self> {
        let (&kind, rest) = bytes.strip_prefix(HEADER)?.split_first()?;
        let (id, rest) = rest.split_at_checked(32)?;
        let id = Fingerprint::from_bytes(id.try_into().ok()?);
        match (kind, rest) {
            (0, []) => Some(Self::Probe(id)),
            (1, [hi, lo]) => Some(Self::Answer(id, u16::from_be_bytes([*hi, *lo]))),
            (2, []) => Some(Self::Browse(id)),
            (3, [hi, lo, role, fields @ ..]) => {
                let port = u16::from_be_bytes([*hi, *lo]);
                let role = match role {
                    0 => Role::Listen,
                    1 => Role::Connect,
                    _ => return None,
                };
                let (name, rest) = field(fields)?;
                let (platform, rest) = field(rest)?;
                (port != 0 && rest.is_empty()).then(|| Self::Service {
                    identity: id,
                    port,
                    role,
                    name: name.to_owned(),
                    platform: platform.to_owned(),
                })
            }
            _ => None,
        }
    }
}

fn field(bytes: &[u8]) -> Option<(&str, &[u8])> {
    let (&len, bytes) = bytes.split_first()?;
    let (value, rest) = bytes.split_at_checked(len.into())?;
    let text = std::str::from_utf8(value).ok()?;
    (!text.is_empty() && !text.chars().any(char::is_control)).then_some((text, rest))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn legacy_bytes_and_directory_messages_round_trip() {
        let id = Fingerprint::from_bytes([7; 32]);
        let mut probe = b"CGLD\x01\x00".to_vec();
        probe.extend_from_slice(&[7; 32]);
        assert_eq!(Message::Probe(id).encode(), probe);
        probe[5] = 1;
        probe.extend_from_slice(&24800u16.to_be_bytes());
        assert_eq!(Message::Answer(id, 24800).encode(), probe);
        for message in [
            Message::Probe(id),
            Message::Answer(id, 24800),
            Message::Browse(id),
            Message::Service {
                identity: id,
                port: 24800,
                role: Role::Connect,
                name: "A PC".into(),
                platform: "windows".into(),
            },
        ] {
            let mut bytes = message.encode();
            assert_eq!(Message::decode(&bytes), Some(message));
            assert_eq!(Message::decode(&bytes[..bytes.len() - 1]), None);
            bytes.push(0);
            assert_eq!(Message::decode(&bytes), None);
        }
    }
}
