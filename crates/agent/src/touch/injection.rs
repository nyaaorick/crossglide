//! 同一连接上，下一轮接管必须等上一轮边缘返回得到 Mac 确认。

use std::time::Duration;

use crossglide_touch::edge::Edge;
use crossglide_touch::frame::{self, Frame};
use crossglide_touch::report::{self, FEED_REPORT_LEN};
use tokio::sync::oneshot;
use tokio::time::{Instant, timeout_at};

use crate::control::Control;
use crate::proto::{Request, Response};

pub(super) trait InputOutput {
    fn report(&mut self, report: &[u8; FEED_REPORT_LEN]);
    fn release_keys(&mut self);
}

/// 缓存最近送出的帧，供输入中断和边缘返回走同一条释放路径。
pub(super) struct InjectedInput<O> {
    pub output: O,
    pub(super) last: Option<Frame>,
}

impl<O: InputOutput> InjectedInput<O> {
    pub fn new(output: O) -> Self {
        Self { output, last: None }
    }

    pub fn frame(&mut self, frame: Frame) {
        self.output.report(&report::touchpad(&frame));
        self.last = Some(frame);
    }

    pub fn lift(&mut self) {
        if let Some(last) = self.last.take()
            && (last.touching() || last.button)
        {
            self.output.report(&report::touchpad(&last.lifted()));
        }
    }

    pub fn release(&mut self) {
        self.lift();
        self.output.release_keys();
    }
}

pub(super) trait Injection {
    type Output: InputOutput;
    fn input(&mut self) -> &mut InjectedInput<Self::Output>;
    fn enter(&mut self, entry: Option<(Edge, f64)>, returns: Vec<Edge>) -> Response;
    fn leave(&mut self);
    fn key(&mut self, code: u16, down: bool);
}

#[derive(Clone, Copy)]
enum Takeover {
    Fresh,
    Active {
        round: Option<u64>,
        last_seq: Option<u16>,
    },
    Released {
        round: Option<u64>,
    },
}

pub(super) struct InjectionSession<D> {
    rounds: bool,
    takeover: Takeover,
    pub device: D,
    // 仅注入线程读写。发送任务取消、超时或出错后，这个接收端永久关闭。
    pending: Option<oneshot::Receiver<()>>,
}

impl<D: Injection> InjectionSession<D> {
    pub fn new(device: D, rounds: bool) -> Self {
        Self {
            device,
            rounds,
            takeover: Takeover::Fresh,
            pending: None,
        }
    }

    pub fn request(&mut self, request: Request, peer: &str) -> Response {
        match request {
            Request::TouchEnter {
                round,
                entry,
                returns,
            } => {
                if let Some(pending) = &mut self.pending {
                    if pending.try_recv().is_err() {
                        return Response::Error {
                            message: "上一轮 TouchReturn 尚未得到确认".into(),
                        };
                    }
                    self.pending = None;
                }
                if round.is_some() != self.rounds {
                    return Response::Error {
                        message: "TouchEnter 的轮次与协商的能力不符".into(),
                    };
                }
                match self.takeover {
                    Takeover::Fresh => {}
                    Takeover::Released { round: previous } if round > previous => {}
                    _ if !self.rounds => {
                        return Response::Error {
                            message: "对端无法隔离迟到触控帧，请重新连接或升级两端后再接管".into(),
                        };
                    }
                    _ => {
                        return Response::Error {
                            message: "请在归还输入后使用新的接管轮次".into(),
                        };
                    }
                }
                let response = self.device.enter(entry, returns);
                if matches!(response, Response::Ok) {
                    self.takeover = Takeover::Active {
                        round,
                        last_seq: None,
                    };
                    tracing::info!("touch: {peer} gave this PC control");
                }
                response
            }
            Request::TouchLeave => {
                self.leave();
                tracing::info!("touch: control is back on {peer}");
                Response::Ok
            }
            Request::Key { code, down } => {
                self.device.key(code, down);
                Response::Ok
            }
            _ => Response::Error {
                message: "the PC doesn't take that request".into(),
            },
        }
    }

    // 数据报与控制请求在同一注入线程上处理，排队时的归属可能已经改变。
    pub fn datagram(&mut self, packet: &[u8]) -> bool {
        let Takeover::Active { round, last_seq } = &mut self.takeover else {
            return false;
        };
        let Some(frame) = Frame::decode_for_round(packet, *round) else {
            return false;
        };
        if last_seq.is_some_and(|last| !frame::is_newer(frame.seq, last)) {
            return false;
        }
        *last_seq = Some(frame.seq);
        self.device.input().frame(frame);
        true
    }

    fn leave(&mut self) {
        self.device.leave();
        if let Takeover::Active { round, .. } = self.takeover {
            self.takeover = Takeover::Released { round };
        }
    }

    pub fn edge_return(&mut self, edge: Edge, along: f64) -> EdgeReturn {
        let (confirmed, pending) = oneshot::channel();
        self.pending = Some(pending);
        self.leave();
        EdgeReturn {
            edge,
            along,
            confirmed,
        }
    }
}

pub(super) struct EdgeReturn {
    edge: Edge,
    along: f64,
    confirmed: oneshot::Sender<()>,
}

impl EdgeReturn {
    pub async fn send(self, control: &Control) -> anyhow::Result<()> {
        let request = Request::TouchReturn {
            edge: self.edge,
            along: self.along,
        };
        let deadline = Instant::now() + Duration::from_secs(2);
        let reply = timeout_at(deadline, control.request(request))
            .await
            .map_err(|_| anyhow::anyhow!("TouchReturn 回执超时"))??;
        // 回执和计时器可能同时就绪，以控制流读取回执的时刻判断是否逾期。
        anyhow::ensure!(
            reply.arrived < control.clock.at(deadline.into_std()),
            "TouchReturn 回执超时"
        );
        anyhow::ensure!(reply.body == Response::Ok, "TouchReturn: {:?}", reply.body);
        let _ = self.confirmed.send(());
        Ok(())
    }
}
