use std::sync::Arc;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering::SeqCst};
use std::time::Duration;

use crossglide_touch::edge::{Edge, Rect};
use crossglide_touch::keymap::{CommandKey, Hotkey};
use crossglide_touch::mac::TapEvent;
use quinn::{Connection, Endpoint};
use tokio::sync::{mpsc, oneshot, watch};
use tokio::task::JoinHandle;
use tokio::time::timeout;

use super::{Capture, Registration, run};
use crate::clock::SessionClock;
use crate::config::Role;
use crate::control::{self, Control, Handled};
use crate::identity::Identity;
use crate::proto::{Request, Response};
use crate::tls;
use crate::touch::{
    Hint, InputOwner, OwnerTarget, Session, TouchSettings, on_hint, request_owner, subscribe_owner,
};

const DISPLAY: Rect = Rect {
    x: -1440.0,
    y: 0.0,
    w: 1440.0,
    h: 900.0,
};

struct TestCapture {
    available: AtomicBool,
    interruptions: AtomicU64,
    active: AtomicBool,
}

impl Capture for TestCapture {
    fn generation(&self) -> Option<u64> {
        self.available
            .load(SeqCst)
            .then(|| self.interruptions.load(SeqCst))
    }
    fn location(&self) -> Option<Rect> {
        Some(DISPLAY)
    }
    fn activate(&self, _: &Connection) {
        self.active.store(true, SeqCst);
    }
    fn deactivate(&self) {
        self.active.store(false, SeqCst);
    }
    fn place_pointer(&self, _: Edge, _: f64) {}
    fn edge_handled(&self) {}
}

struct Peer {
    conn: Connection,
    control: Control,
    requests: mpsc::Receiver<Handled>,
    tap: mpsc::UnboundedSender<TapEvent>,
    task: JoinHandle<()>,
    capture: Arc<TestCapture>,
}

impl Peer {
    async fn connect(edges: Vec<Edge>) -> Self {
        let address = "127.0.0.1:0".parse().unwrap();
        let [mac, pc] = std::array::from_fn(|_| Identity::generate().unwrap());
        let server = Endpoint::server(tls::server_config(&mac).unwrap(), address).unwrap();
        let client = Endpoint::client(address).unwrap();
        let connect = client
            .connect_with(
                tls::client_config(&pc).unwrap(),
                server.local_addr().unwrap(),
                tls::SERVER_NAME,
            )
            .unwrap();
        let (mac_conn, pc_conn) =
            tokio::try_join!(async { server.accept().await.unwrap().await }, connect).unwrap();
        assert_eq!(tls::peer_fingerprint(&mac_conn), Some(pc.fingerprint));
        assert_eq!(tls::peer_fingerprint(&pc_conn), Some(mac.fingerprint));
        let ((mac_stream, _), (pc_stream, _)) = tokio::try_join!(
            control::open(&mac_conn, Role::Listen),
            control::open(&pc_conn, Role::Connect),
        )
        .unwrap();
        let (control, requests, mac_io) = control::serve(mac_stream, SessionClock::start());
        let (peer_control, peer_requests, pc_io) = control::serve(pc_stream, SessionClock::start());
        tokio::spawn(mac_io);
        tokio::spawn(pc_io);

        let capture = Arc::new(TestCapture {
            available: AtomicBool::new(true),
            interruptions: AtomicU64::new(0),
            active: AtomicBool::new(false),
        });
        let (tap, mut events) = mpsc::unbounded_channel();
        let session = Session {
            conn: mac_conn,
            control,
            peer: "回环对端".into(),
        };
        let registration = Registration::new(&session.conn);
        let task = tokio::spawn({
            let capture = capture.clone();
            async move {
                let settings = TouchSettings {
                    edges,
                    hotkey: Hotkey::DEFAULT.parse().unwrap(),
                    command: CommandKey::Win,
                };
                run(
                    &*capture,
                    &settings,
                    session,
                    requests,
                    &mut events,
                    registration,
                )
                .await;
            }
        });
        Self {
            conn: pc_conn,
            control: peer_control,
            requests: peer_requests,
            tap,
            task,
            capture,
        }
    }

    async fn expect(&mut self, request: Request) -> oneshot::Sender<Response> {
        let (received, reply) = timeout(Duration::from_secs(5), self.requests.recv())
            .await
            .unwrap_or_else(|_| panic!("等待对端收到 {request:?} 超时"))
            .unwrap();
        assert_eq!(received, request);
        reply
    }

    async fn enter(&mut self) -> oneshot::Sender<Response> {
        self.expect(Request::TouchEnter {
            entry: None,
            returns: vec![],
        })
        .await
    }

    async fn leave(&mut self) {
        self.expect(Request::TouchLeave)
            .await
            .send(Response::Ok)
            .unwrap();
    }

    async fn takeover(&mut self) {
        let request = tokio::spawn(request_owner(OwnerTarget::Windows));
        self.enter().await.send(Response::Ok).unwrap();
        request.await.unwrap().unwrap();
        assert!(self.capture.active.load(SeqCst));
    }
}

async fn wait_owner(owner: &mut watch::Receiver<InputOwner>, expected: InputOwner) {
    timeout(Duration::from_secs(5), owner.wait_for(|o| *o == expected))
        .await
        .unwrap_or_else(|_| panic!("等待输入归属变为 {expected:?} 超时"))
        .unwrap();
}

#[tokio::test]
async fn ownership_follows_only_the_current_confirmed_session() {
    timeout(Duration::from_secs(30), async {
        let (hint_tx, hint) = watch::channel(None);
        on_hint(move |value| {
            hint_tx.send_replace(value);
        });
        let mut owner = subscribe_owner();
        assert_eq!(*owner.borrow_and_update(), InputOwner::Mac);
        assert!(request_owner(OwnerTarget::Windows).await.is_err());
        let mut first = Peer::connect(vec![]).await;
        first.capture.available.store(false, SeqCst);
        assert!(request_owner(OwnerTarget::Windows).await.is_err());
        first.capture.available.store(true, SeqCst);

        let request = tokio::spawn(request_owner(OwnerTarget::Windows));
        first
            .enter()
            .await
            .send(Response::Error {
                message: "拒绝接管".into(),
            })
            .unwrap();
        assert!(request.await.unwrap().is_err());
        assert!(!owner.has_changed().unwrap());
        assert!(!first.capture.active.load(SeqCst));

        let request = tokio::spawn(request_owner(OwnerTarget::Windows));
        let late = first.enter().await;
        assert!(request.await.unwrap().is_err());
        first.leave().await;
        late.send(Response::Ok).unwrap();
        assert!(!owner.has_changed().unwrap());

        // 确认返回前 Quartz 曾禁用又恢复事件监听，本次接管仍须作废。
        let interrupted = tokio::spawn(request_owner(OwnerTarget::Windows));
        let reply = first.enter().await;
        first.capture.interruptions.fetch_add(1, SeqCst);
        reply.send(Response::Ok).unwrap();
        assert!(interrupted.await.unwrap().is_err());
        first.leave().await;
        assert!(!owner.has_changed().unwrap());

        let request = tokio::spawn(request_owner(OwnerTarget::Windows));
        let reply = first.enter().await;
        let duplicate = tokio::spawn(request_owner(OwnerTarget::Windows));
        assert!(!owner.has_changed().unwrap());
        assert!(!first.capture.active.load(SeqCst));
        reply.send(Response::Ok).unwrap();
        request.await.unwrap().unwrap();
        duplicate.await.unwrap().unwrap();
        let windows = InputOwner::Windows {
            display: DISPLAY,
            edge: None,
        };
        wait_owner(&mut owner, windows).await;
        request_owner(OwnerTarget::Windows).await.unwrap();
        assert!(!owner.has_changed().unwrap());
        first.tap.send(TapEvent::Hotkey).unwrap();
        first.leave().await;
        wait_owner(&mut owner, InputOwner::Mac).await;
        assert!(!first.capture.active.load(SeqCst));

        first.tap.send(TapEvent::Hotkey).unwrap();
        first.enter().await.send(Response::Ok).unwrap();
        wait_owner(&mut owner, windows).await;
        assert_eq!(*hint.borrow(), None);
        first.tap.send(TapEvent::CaptureLost).unwrap();
        first.leave().await;
        wait_owner(&mut owner, InputOwner::Mac).await;

        first.takeover().await;
        first.capture.available.store(false, SeqCst);
        first.leave().await;
        wait_owner(&mut owner, InputOwner::Mac).await;
        assert!(!first.capture.active.load(SeqCst));
        first.capture.available.store(true, SeqCst);

        let old_request = tokio::spawn(request_owner(OwnerTarget::Windows));
        let stale = first.enter().await;
        let mut second = Peer::connect(vec![Edge::Left]).await;
        let edge_display = Rect { x: 0.0, ..DISPLAY };
        second
            .tap
            .send(TapEvent::Edge {
                edge: Edge::Left,
                along: 0.25,
                display: edge_display,
            })
            .unwrap();
        let edge_enter = Request::TouchEnter {
            entry: Some((Edge::Right, 0.25)),
            returns: vec![Edge::Right],
        };
        second
            .expect(edge_enter.clone())
            .await
            .send(Response::Ok)
            .unwrap();
        let at_edge = InputOwner::Windows {
            display: edge_display,
            edge: Some(Edge::Left),
        };
        wait_owner(&mut owner, at_edge).await;
        assert_eq!(
            *hint.borrow(),
            Some(Hint {
                display: edge_display,
                edge: Edge::Left
            })
        );
        stale.send(Response::Ok).unwrap();
        assert!(old_request.await.unwrap().is_err());
        first.leave().await;
        first.task.await.unwrap();
        assert!(!owner.has_changed().unwrap());
        assert!(!first.capture.active.load(SeqCst));
        assert!(second.capture.active.load(SeqCst));

        let reply = second
            .control
            .request(Request::TouchReturn {
                edge: Edge::Right,
                along: 0.5,
            })
            .await
            .unwrap();
        assert_eq!(reply.body, Response::Ok);
        wait_owner(&mut owner, InputOwner::Mac).await;
        second
            .tap
            .send(TapEvent::Edge {
                edge: Edge::Left,
                along: 0.25,
                display: edge_display,
            })
            .unwrap();
        second.expect(edge_enter).await.send(Response::Ok).unwrap();
        wait_owner(&mut owner, at_edge).await;
        second.task.abort();
        assert!((&mut second.task).await.unwrap_err().is_cancelled());
        second
            .expect(Request::TouchLeave)
            .await
            .send(Response::Ok)
            .unwrap();
        wait_owner(&mut owner, InputOwner::Mac).await;
        assert!(!second.capture.active.load(SeqCst));
        assert_eq!(*hint.borrow(), None);

        let mut third = Peer::connect(vec![]).await;
        third.takeover().await;
        request_owner(OwnerTarget::Mac).await.unwrap();
        third.leave().await;
        request_owner(OwnerTarget::Mac).await.unwrap();
        third.takeover().await;
        let mut fourth = Peer::connect(vec![]).await;
        third.leave().await;
        third.task.await.unwrap();
        wait_owner(&mut owner, InputOwner::Mac).await;
        assert!(!third.capture.active.load(SeqCst));
        fourth.takeover().await;
        fourth.conn.close(0u32.into(), b"disconnect");
        fourth.task.await.unwrap();
        wait_owner(&mut owner, InputOwner::Mac).await;
        assert!(!fourth.capture.active.load(SeqCst));
    })
    .await
    .expect("回环触控会话测试超时");
}
