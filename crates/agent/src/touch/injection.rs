//! 同一连接上，下一轮接管必须等上一轮边缘返回得到 Mac 确认。

use std::time::Duration;

use crossglide_touch::edge::Edge;
use crossglide_touch::frame::Frame;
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

    pub fn frame(&mut self, frame: Frame) -> &Frame {
        self.output.report(&report::touchpad(&frame));
        self.last.insert(frame)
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
    fn enter(&mut self, entry: Option<(Edge, f64)>, returns: Vec<Edge>) -> Response;
    fn leave(&mut self);
    fn key(&mut self, code: u16, down: bool);
}

pub(super) struct InjectionSession<D> {
    pub device: D,
    // 仅注入线程读写。发送任务取消、超时或出错后，这个接收端永久关闭。
    pending: Option<oneshot::Receiver<()>>,
}

impl<D: Injection> InjectionSession<D> {
    pub fn new(device: D) -> Self {
        Self {
            device,
            pending: None,
        }
    }

    pub fn request(&mut self, request: Request, peer: &str) -> Response {
        match request {
            Request::TouchEnter { entry, returns } => {
                if let Some(pending) = &mut self.pending {
                    if pending.try_recv().is_err() {
                        return Response::Error {
                            message: "上一轮 TouchReturn 尚未得到确认".into(),
                        };
                    }
                    self.pending = None;
                }
                let response = self.device.enter(entry, returns);
                if matches!(response, Response::Ok) {
                    tracing::info!("touch: {peer} gave this PC control");
                }
                response
            }
            Request::TouchLeave => {
                self.device.leave();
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

    pub fn edge_return(&mut self, edge: Edge, along: f64) -> EdgeReturn {
        let (confirmed, pending) = oneshot::channel();
        self.pending = Some(pending);
        self.device.leave();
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
