use crate::Receiver;
use anyhow::{Context, Result, bail};
use std::ffi::OsString;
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
pub async fn run_command(usage: &str, mut args: impl Iterator<Item = OsString>) -> Result<()> {
    let Some(command) = args.next() else {
        println!("Usage: {usage} start [state-directory]");
        return Ok(());
    };
    let state_dir = args.next().map(PathBuf::from);
    if command != "start" || args.next().is_some() {
        bail!("Usage: {usage} start [state-directory]");
    }
    let dir = state_dir
        .or_else(|| dirs::data_local_dir().map(|p| p.join("crossglide/airplay")))
        .context("could not locate the user data directory")?;
    let interrupt = stop_signal()?;
    tokio::pin!(interrupt);
    let mut receiver = Receiver::default();
    let port = receiver.start(&dir).await?;
    writeln!(
        stdout(),
        "Crossglide is listening on TCP {port}. Press Ctrl+C to stop."
    )?;
    loop {
        tokio::select! {
            biased;
            _ = &mut interrupt => break,
            connection = receiver.accept() => {
                let (_stream, peer) = connection?;
                writeln!(stdout(), "Accepted a TCP connection from {peer}.")?;
            }
        }
    }
    receiver.stop()?;
    println!("Receiver stopped.");
    Ok(())
}
