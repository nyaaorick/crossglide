use anyhow::{Context, Result, bail};
use crossglide_airplay::Receiver;
use std::io::{Write, stdout};
use std::path::PathBuf;

#[cfg(unix)]
fn stop_signal() -> std::io::Result<impl Future<Output = ()>> {
    use tokio::signal::unix::{SignalKind, signal};
    let mut interrupt = signal(SignalKind::interrupt())?;
    let mut terminate = signal(SignalKind::terminate())?;
    Ok(async move {
        tokio::select! { _ = interrupt.recv() => (), _ = terminate.recv() => () }
    })
}

#[cfg(windows)]
fn stop_signal() -> std::io::Result<impl Future<Output = ()>> {
    let mut interrupt = tokio::signal::windows::ctrl_c()?;
    Ok(async move {
        interrupt.recv().await;
    })
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> Result<()> {
    let mut args = std::env::args_os().skip(1);
    let Some(command) = args.next() else {
        println!("运行 crossglide-airplay start [状态目录] 启动。");
        return Ok(());
    };
    let state_dir = args.next().map(PathBuf::from);
    if command != "start" || args.next().is_some() {
        bail!("用法：crossglide-airplay start [状态目录]");
    }
    let dir = state_dir
        .or_else(|| dirs::data_local_dir().map(|p| p.join("crossglide/airplay")))
        .context("无法定位用户数据目录")?;
    let interrupt = stop_signal()?;
    tokio::pin!(interrupt);
    let mut receiver = Receiver::default();
    let port = receiver.start(&dir).await?;
    writeln!(stdout(), "Crossglide 已发布，TCP {port}。按 Ctrl+C 停止。")?;
    loop {
        tokio::select! {
            biased;
            _ = &mut interrupt => break,
            connection = receiver.accept() => {
                let (_stream, peer) = connection?;
                writeln!(stdout(), "收到来自 {peer} 的 TCP 连接。")?;
            }
        }
    }
    receiver.stop()?;
    println!("接收已停止。");
    Ok(())
}
