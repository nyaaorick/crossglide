//! Emit the UxPlay lifecycle messages used by the installed tray smoke test.
use std::env;
use std::fs;
use std::io::{self, Read};
use std::net::TcpListener;

fn main() -> io::Result<()> {
    let listener = TcpListener::bind(("127.0.0.1", 0))?;
    let record = env::current_exe()?.with_extension("launch");
    let mut launch = format!(
        "{}\n{}\n",
        std::process::id(),
        listener.local_addr()?.port()
    );
    for arg in env::args().skip(1) {
        launch.push_str(&arg);
        launch.push('\n');
    }
    let staging = record.with_extension("tmp");
    fs::write(&staging, launch)?;
    fs::rename(staging, record)?;
    println!("Initialized server socket(s)");
    for stream in listener.incoming() {
        let mut stream = stream?;
        println!(
            "Accepted IPv4 client on socket 7, port {}",
            stream.peer_addr()?.port()
        );
        let _ = stream.read(&mut [0]);
        println!("Connection closed on socket 7");
    }
    Ok(())
}
