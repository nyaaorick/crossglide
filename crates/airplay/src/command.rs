use crate::{Mirroring, Receiver, SessionState};
use anyhow::{Context, Result, bail};
use std::ffi::OsString;
use std::io::{IsTerminal, Write, stderr, stdout};
use std::path::{Path, PathBuf};

/// Shared by the foreground command and tray so both acquire the same receiver lock.
pub fn default_state_dir() -> Option<PathBuf> {
    dirs::data_local_dir().map(|dir| dir.join("crossglide/airplay"))
}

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
    let usage = format!("Usage: {usage} <start|discover> [state-directory]");
    let Some(command) = args.next() else {
        writeln!(stdout(), "{usage}")?;
        return Ok(());
    };
    let state_dir = args.next().map(PathBuf::from);
    if (command != "start" && command != "discover") || args.next().is_some() {
        bail!("{usage}");
    }
    let dir = state_dir
        .or_else(default_state_dir)
        .context("could not locate the user data directory")?;
    let interrupt = stop_signal()?;
    if command == "discover" {
        discover(&dir, interrupt).await?;
    } else {
        mirror(&dir, interrupt).await?;
    }
    writeln!(stdout(), "Receiver stopped.")?;
    Ok(())
}

async fn mirror(dir: &Path, interrupt: impl Future<Output = ()>) -> Result<()> {
    let mut receiver = Mirroring::start(dir)?;
    tokio::pin!(interrupt);
    let session = async {
        writeln!(stdout(), "Starting UxPlay. Press Ctrl+C to stop.")?;
        loop {
            tokio::select! {
                biased;
                _ = &mut interrupt => return Ok(()),
                state = receiver.next_state() => match state? {
                    SessionState::Pairing(code) => {
                        writeln!(stdout(), "AirPlay session: waiting for authorization.")?;
                        let mut terminal = stderr();
                        if terminal.is_terminal() {
                            writeln!(terminal, "Enter this code on the sender: {}", code.as_str())?;
                        }
                    }
                    state => writeln!(stdout(), "AirPlay session: {state:?}")?,
                },
            }
        }
    }
    .await;
    session.and(receiver.stop().await)
}

async fn discover(dir: &Path, interrupt: impl Future<Output = ()>) -> Result<()> {
    tokio::pin!(interrupt);
    let mut receiver = Receiver::default();
    let port = tokio::select! {
        biased;
        _ = &mut interrupt => return Ok(()),
        port = receiver.start(dir) => port?,
    };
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
    receiver.stop()
}
