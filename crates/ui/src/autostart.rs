//! Starting the tray app at login: a `Run` registry value on Windows, a LaunchAgent on macOS.
//! macOS 登录时启动安装包中的程序。源码构建使用配置目录中的调试副本。
//! Windows 优先启动 MSI 登记的程序，缺少安装版时使用当前程序。

#[cfg(any(windows, target_os = "macos", test))]
use std::path::PathBuf;

#[cfg(any(windows, target_os = "macos"))]
use anyhow::Context;
#[cfg(any(windows, target_os = "macos", test))]
use anyhow::Result;

pub fn supported() -> bool {
    cfg!(any(windows, target_os = "macos"))
}

#[cfg(any(windows, target_os = "macos"))]
fn exe() -> Result<PathBuf> {
    std::env::current_exe().context("can't find this program's path")
}

#[cfg(any(windows, test))]
fn login_command(
    installed: Option<PathBuf>,
    current: impl FnOnce() -> Result<PathBuf>,
) -> Result<String> {
    let path = match installed.filter(|path| path.is_file()) {
        Some(path) => path,
        None => current()?,
    };
    Ok(format!("\"{}\"", path.display()))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn login_uses_existing_installation_or_current_program() {
        let installed = std::env::current_exe().unwrap();
        assert_eq!(
            login_command(Some(installed.clone()), || panic!("不应回退")).unwrap(),
            format!("\"{}\"", installed.display())
        );
        for marker in [None, Some(installed.join("missing.exe"))] {
            assert_eq!(
                login_command(marker, || Ok(PathBuf::from("source build/crossglide.exe"))).unwrap(),
                "\"source build/crossglide.exe\""
            );
        }
    }
}

#[cfg(windows)]
mod platform {
    use anyhow::{Context, Result};
    use winreg::RegKey;
    use winreg::enums::{HKEY_CURRENT_USER, KEY_READ, KEY_SET_VALUE};

    const KEY: &str = r"Software\Microsoft\Windows\CurrentVersion\Run";
    const VALUE: &str = "Crossglide";

    fn installed() -> Option<std::path::PathBuf> {
        RegKey::predef(HKEY_CURRENT_USER)
            .open_subkey(r"Software\Crossglide\Installer")
            .and_then(|key| key.get_value::<String, _>("Executable"))
            .ok()
            .map(std::path::PathBuf::from)
    }

    pub fn launch_label() -> &'static str {
        if installed().is_some_and(|path| super::exe().is_ok_and(|exe| exe == path)) {
            "Crossglide（MSI 安装版）"
        } else {
            "Crossglide（源码调试）"
        }
    }

    pub fn enabled() -> bool {
        RegKey::predef(HKEY_CURRENT_USER)
            .open_subkey_with_flags(KEY, KEY_READ)
            .and_then(|key| key.get_value::<String, _>(VALUE))
            .is_ok_and(|command| !command.is_empty())
    }

    /// 安装和升级时由 MSI 迁移已启用的登录项。
    pub fn refresh() -> Result<()> {
        Ok(())
    }

    pub fn set(on: bool) -> Result<()> {
        let (key, _) = RegKey::predef(HKEY_CURRENT_USER)
            .create_subkey_with_flags(KEY, KEY_SET_VALUE)
            .context("can't open the Run key")?;
        if on {
            let command = super::login_command(installed(), super::exe)?;
            key.set_value(VALUE, &command)
                .context("can't write the Run value")
        } else {
            match key.delete_value(VALUE) {
                Err(e) if e.kind() != std::io::ErrorKind::NotFound => {
                    Err(e).context("can't delete the Run value")
                }
                _ => Ok(()),
            }
        }
    }
}

#[cfg(target_os = "macos")]
mod platform {
    use std::ffi::OsStr;
    use std::fs;
    use std::os::unix::ffi::OsStrExt;
    use std::path::{Path, PathBuf};

    use anyhow::{Context, Result};

    const LABEL: &str = "com.crossglide.tray";

    /// The copy of the tray app that login starts. A checkout usually lives in Desktop or
    /// Documents, which macOS guards: a program started there at login, with no Terminal around
    /// it, hangs until someone answers the folder-access prompt. The config directory isn't
    /// guarded. The copy keeps the build's signature, so its Accessibility permission carries over
    /// as long as the build is signed with a certificate (scripts/sign-mac.sh).
    fn source_copy() -> Result<PathBuf> {
        Ok(crossglide_agent::config::default_dir()?.join("crossglide"))
    }

    /// Copies this build over the installed one, if it's a different file. It's written beside it
    /// and renamed over it: overwriting a program in place, even one that isn't running, can get
    /// it killed for an invalid signature when it next starts.
    fn install(exe: &Path, to: &Path) -> Result<()> {
        if fs::read(exe).ok() == fs::read(to).ok() {
            return Ok(());
        }
        if let Some(dir) = to.parent() {
            fs::create_dir_all(dir)?;
        }
        let partial = to.with_extension("new");
        fs::copy(exe, &partial).with_context(|| format!("can't copy to {}", partial.display()))?;
        fs::rename(&partial, to).with_context(|| format!("can't replace {}", to.display()))
    }

    fn bundle(exe: &Path) -> Option<&Path> {
        let app = exe.parent()?.parent()?.parent()?;
        (app.extension()? == "app" && exe.ends_with("Contents/MacOS/crossglide")).then_some(app)
    }

    pub fn launch_label() -> &'static str {
        if super::exe().is_ok_and(|exe| bundle(&exe).is_some()) {
            "Crossglide（应用包）"
        } else {
            "Crossglide（源码调试）"
        }
    }

    fn login_target(exe: &Path) -> Result<PathBuf> {
        if let Some(app) = bundle(exe) {
            let user_apps = dirs::home_dir()
                .context("no home directory")?
                .join("Applications");
            anyhow::ensure!(
                app.parent() == Some(Path::new("/Applications"))
                    || app.parent() == Some(&user_apps),
                "move the app to /Applications or ~/Applications before enabling Start at login"
            );
            return Ok(exe.to_owned());
        }
        let to = source_copy()?;
        if exe != to {
            install(exe, &to)?;
        }
        Ok(to)
    }

    pub fn refresh() -> Result<()> {
        if !enabled() {
            return Ok(());
        }
        let exe = super::exe()?;
        if bundle(&exe).is_none() {
            // 源码启动时保留已安装的应用，旧路径或损坏的登录项由当前构建修复。
            let target = std::process::Command::new("/usr/bin/plutil")
                .args(["-extract", "ProgramArguments.0", "raw", "-n", "-o", "-"])
                .arg(plist()?)
                .output()?;
            let registered = Path::new(OsStr::from_bytes(&target.stdout));
            if target.status.success() && bundle(registered).is_some() && registered.is_file() {
                return Ok(());
            }
        }
        set_plist(&login_target(&exe)?)
    }

    fn plist() -> Result<PathBuf> {
        Ok(dirs::home_dir()
            .context("no home directory")?
            .join("Library/LaunchAgents")
            .join(format!("{LABEL}.plist")))
    }

    pub fn enabled() -> bool {
        plist().is_ok_and(|p| p.exists())
    }

    pub fn set(on: bool) -> Result<()> {
        let path = plist()?;
        if !on {
            return match fs::remove_file(&path) {
                Err(e) if e.kind() != std::io::ErrorKind::NotFound => {
                    Err(e).with_context(|| format!("can't delete {}", path.display()))
                }
                _ => Ok(()),
            };
        }
        enable(&super::exe()?)
    }

    fn enable(exe: &Path) -> Result<()> {
        set_plist(&login_target(exe)?)
    }

    fn set_plist(exe: &Path) -> Result<()> {
        let path = plist()?;
        let exe = exe
            .to_str()
            .context("this program's path isn't valid UTF-8")?
            .replace('&', "&amp;")
            .replace('<', "&lt;");
        let plist = format!(
            r#"<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>{LABEL}</string>
    <key>ProgramArguments</key>
    <array>
        <string>{exe}</string>
    </array>
    <key>RunAtLoad</key>
    <true/>
</dict>
</plist>
"#
        );
        if let Some(dir) = path.parent() {
            fs::create_dir_all(dir)?;
        }
        fs::write(&path, plist).with_context(|| format!("can't write {}", path.display()))
    }

    #[cfg(test)]
    mod tests {
        use super::*;

        // 由 verify.py 运行，使用解包后的程序路径和独立 HOME。
        #[test]
        #[ignore = "需要测试安装目录"]
        fn toggle_installed_login() {
            let home = PathBuf::from(std::env::var_os("CROSSGLIDE_TEST_HOME").unwrap());
            assert_eq!(dirs::home_dir().unwrap(), home);
            let exe = home.join("Applications/Crossglide.app/Contents/MacOS/crossglide");
            assert!(exe.is_file());
            if enabled() {
                set(false).unwrap();
            } else {
                enable(&exe).unwrap();
            }
        }

        #[test]
        #[ignore = "需要测试安装目录"]
        fn repair_source_login() {
            let home = PathBuf::from(std::env::var_os("CROSSGLIDE_TEST_HOME").unwrap());
            assert_eq!(dirs::home_dir().unwrap(), home);
            let path = plist().unwrap();
            let installed = fs::read(&path).unwrap();
            let copy = source_copy().unwrap();
            refresh().unwrap();
            assert_eq!(fs::read(&path).unwrap(), installed);
            assert!(!copy.exists());

            let old = home.join("old/Library/Application Support/crossglide/crossglide");
            set_plist(&old).unwrap();
            for broken in [fs::read(&path).unwrap(), Vec::new()] {
                fs::write(&path, broken).unwrap();
                refresh().unwrap();
                let repaired = fs::read(&path).unwrap();
                set_plist(&copy).unwrap();
                assert_eq!(repaired, fs::read(&path).unwrap());
                assert_eq!(
                    fs::read(&copy).unwrap(),
                    fs::read(super::super::exe().unwrap()).unwrap()
                );
                fs::remove_file(&copy).unwrap();
            }
        }

        #[test]
        fn login_uses_the_installed_executable() {
            let exe = Path::new("/Applications/Crossglide.app/Contents/MacOS/crossglide");
            assert_eq!(login_target(exe).unwrap(), exe);
            assert!(
                login_target(Path::new("/tmp/Crossglide.app/Contents/MacOS/crossglide")).is_err()
            );
            assert!(bundle(Path::new("/src/target/debug/crossglide")).is_none());
        }
    }
}

#[cfg(not(any(windows, target_os = "macos")))]
mod platform {
    use anyhow::{Result, bail};

    pub fn enabled() -> bool {
        false
    }

    pub fn refresh() -> Result<()> {
        Ok(())
    }

    pub fn set(_on: bool) -> Result<()> {
        bail!("starting at login isn't supported on this system")
    }
}

#[cfg(any(target_os = "macos", windows))]
pub use platform::launch_label;
pub use platform::{enabled, refresh, set};
