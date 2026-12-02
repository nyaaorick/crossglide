//! 按需启动本机的 UxPlay 接收端。Bonjour 和 AirPlay 会话均由子进程持有。
use anyhow::{Context, Result, bail, ensure};
use mdns_sd::{ServiceDaemon, ServiceEvent};
use std::fs::{self, File};
use std::io::Write;
use std::net::{Ipv4Addr, SocketAddr, TcpStream};
#[cfg(unix)]
use std::os::unix::fs::DirBuilderExt;
use std::path::Path;
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};
use tempfile::NamedTempFile;

const SERVICE: &str = "_airplay._tcp.local.";
const NAME: &str = "Crossglide";

#[derive(Default)]
pub struct Receiver {
    running: Option<Running>,
}

// 显式解锁也释放 fork 后尚未 exec 的进程短暂继承的同一把锁。
struct StateLock(File);

impl Drop for StateLock {
    fn drop(&mut self) {
        let _ = self.0.unlock();
    }
}

struct Running {
    child: Child,
    _lock: StateLock,
    port: u16,
}

impl Running {
    fn stop(&mut self) -> Result<()> {
        if self.child.try_wait()?.is_none() {
            self.child.kill()?;
            self.child.wait()?;
        }
        Ok(())
    }
}

impl Drop for Running {
    fn drop(&mut self) {
        let _ = self.stop();
    }
}

impl Receiver {
    /// 等到 Bonjour 已解析本机的设备标识、且控制端口接受连接后返回。
    pub fn start(&mut self, uxplay: &Path, state_dir: &Path) -> Result<u16> {
        self.start_checked(uxplay, state_dir, wait_for_service)
    }

    fn start_checked(
        &mut self,
        uxplay: &Path,
        state_dir: &Path,
        check: impl FnOnce(&mut Child, &str) -> Result<u16>,
    ) -> Result<u16> {
        if let Some(port) = self.port()? {
            return Ok(port);
        }
        let mut directory = fs::DirBuilder::new();
        directory.recursive(true);
        #[cfg(unix)]
        directory.mode(0o700);
        directory.create(state_dir)?;
        let lock = File::options()
            .write(true)
            .create(true)
            .truncate(false)
            .open(state_dir.join("receiver.lock"))?;
        lock.try_lock().context("接收端状态目录已被占用")?;
        let lock = StateLock(lock);
        let id = device_id(state_dir)?;
        // 独立的空配置阻止用户的 ~/.uxplayrc 覆盖 PIN、端口或发布名称。
        let config = NamedTempFile::new_in(state_dir)?;
        let child = Command::new(uxplay)
            .arg("-rc")
            .arg(config.path())
            .args(["-n", NAME, "-nh", "-m", &id, "-pin", "-reg"])
            .arg(state_dir.join("clients"))
            .arg("-key")
            .arg(state_dir.join("receiver.pem"))
            .args(["-vs", "0", "-as", "0"])
            .stdin(Stdio::null())
            .spawn()
            .context("启动 UxPlay 失败")?;
        let mut running = Running {
            child,
            _lock: lock,
            port: 0,
        };
        running.port = check(&mut running.child, &id)?;
        let port = running.port;
        self.running = Some(running);
        Ok(port)
    }

    /// 检查进程是否意外退出，退出后可在同一实例上再次启动。
    pub fn port(&mut self) -> Result<Option<u16>> {
        let Some(running) = &mut self.running else {
            return Ok(None);
        };
        if let Some(status) = running.child.try_wait()? {
            self.running = None;
            bail!("接收进程意外退出（{status}）");
        }
        Ok(Some(running.port))
    }

    pub fn stop(&mut self) -> Result<()> {
        if let Some(running) = &mut self.running {
            running.stop()?;
            self.running = None;
        }
        Ok(())
    }
}

fn device_id(dir: &Path) -> Result<String> {
    let path = dir.join("device-id");
    if !path.try_exists()? {
        let mut bytes = [0; 6];
        getrandom::fill(&mut bytes)?;
        bytes[0] = (bytes[0] | 2) & !1;
        let mut file = NamedTempFile::new_in(dir)?;
        file.write_all(&bytes)?;
        file.persist_noclobber(&path)?;
    }
    let bytes = fs::read(path)?;
    ensure!(bytes.len() == 6, "接收端设备标识长度错误");
    Ok(bytes
        .iter()
        .map(|b| format!("{b:02X}"))
        .collect::<Vec<_>>()
        .join(":"))
}

fn wait_for_service(child: &mut Child, id: &str) -> Result<u16> {
    let browser = ServiceDaemon::new()?;
    let result = (|| {
        let events = browser.browse(SERVICE)?;
        let deadline = Instant::now() + Duration::from_secs(90);
        while Instant::now() < deadline {
            if let Some(status) = child.try_wait()? {
                bail!("发布服务前 UxPlay 已退出（{status}）");
            }
            let Ok(ServiceEvent::ServiceResolved(info)) =
                events.recv_timeout(Duration::from_millis(200))
            else {
                continue;
            };
            if info
                .get_property_val_str("deviceid")
                .is_some_and(|v| v.eq_ignore_ascii_case(id))
            {
                let port = info.get_port();
                TcpStream::connect_timeout(
                    &SocketAddr::from((Ipv4Addr::LOCALHOST, port)),
                    Duration::from_secs(1),
                )
                .context("已发现接收端，但本机控制端口无法连接")?;
                return Ok(port);
            }
        }
        bail!("等待本机 AirPlay 服务发布超时")
    })();
    browser.shutdown()?.recv_timeout(Duration::from_secs(2))?;
    result
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::net::TcpListener;
    use tempfile::tempdir;

    #[test]
    fn failed_launch_releases_state_for_retry() -> Result<()> {
        let directory = tempdir()?;
        let mut receiver = Receiver::default();
        let missing = directory.path().join("missing");
        assert_eq!(receiver.port()?, None);
        for _ in 0..2 {
            let err = receiver.start(&missing, directory.path()).unwrap_err();
            assert!(err.to_string().contains("启动 UxPlay 失败"), "{err:#}");
            assert_eq!(receiver.port()?, None);
            receiver.stop()?;
        }
        Ok(())
    }

    #[cfg(unix)]
    #[test]
    fn exit_before_advertising_cleans_up() -> Result<()> {
        let directory = tempdir()?;
        let mut receiver = Receiver::default();
        let error = receiver
            .start(Path::new("/usr/bin/false"), directory.path())
            .unwrap_err();
        assert!(
            error.to_string().contains("发布服务前 UxPlay 已退出"),
            "{error:#}"
        );
        let lock = File::options()
            .write(true)
            .open(directory.path().join("receiver.lock"))?;
        lock.try_lock()?;
        assert_eq!(receiver.port()?, None);
        Ok(())
    }

    #[test]
    #[ignore = "需要安装 UxPlay 并允许 Bonjour 组播"]
    fn live_restart() -> Result<()> {
        let uxplay = std::env::var_os("UXPLAY").context("请设置 UXPLAY 可执行文件路径")?;
        let directory = tempdir()?;
        let dir = directory.path();
        let mut receiver = Receiver::default();
        // 发布和监听都已成功、但最后的就绪检查失败，重试必须能占用同一个目录。
        let mut failed_port = None;
        let error = receiver
            .start_checked(uxplay.as_ref(), dir, |child, id| {
                failed_port = Some(wait_for_service(child, id)?);
                bail!("模拟就绪检查失败")
            })
            .unwrap_err();
        assert_eq!(error.to_string(), "模拟就绪检查失败");
        TcpListener::bind((Ipv4Addr::UNSPECIFIED, failed_port.unwrap()))?;
        assert_eq!(receiver.port()?, None);

        for _ in 0..2 {
            let port = receiver.start(uxplay.as_ref(), dir)?;
            assert_eq!(receiver.start(uxplay.as_ref(), dir)?, port);
            let mut other = Receiver::default();
            assert!(other.start(uxplay.as_ref(), dir).is_err());
            receiver.stop()?;
            receiver.stop()?;
            assert_eq!(receiver.port()?, None);
            TcpListener::bind((Ipv4Addr::UNSPECIFIED, port))?;
        }
        Ok(())
    }
}
