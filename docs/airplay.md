# 在 Mac 上验证 AirPlay 接收端发现

接收默认关闭。在接收端机器单独安装 **UxPlay 1.73.6**，先用 `uxplay -v` 核对版本。该版本在 macOS 使用系统 Bonjour；Windows 构建需要 GStreamer 和 Bonjour。安装时需要包含 GStreamer 的 libav、base、good 和 bad 插件。平台构建步骤见 [UxPlay 1.73.6 的说明](https://github.com/FDH2/UxPlay/blob/v1.73.6/README.md)。

在 Crossglide 工作区运行：

```sh
cargo run -p crossglide-airplay -- start
```

若 UxPlay 不在 PATH 中，可在 `start` 后指定可执行文件，再按需指定专用状态目录。默认在用户本地数据目录下的 `crossglide/airplay` 保存设备标识、配对密钥和已登记的客户端。重启时使用同一目录即可保留接收身份。

看到终端输出“Crossglide 已发布”后，在发送端 Mac 打开**控制中心 → 屏幕镜像 → Crossglide**。首次连接时按系统提示输入接收端终端显示的 PIN。按 Ctrl+C 停止；用同一命令重新启动。

## 服务与接口

- Windows 托盘可持有一个 `crossglide_airplay::Receiver`，在工作线程调用阻塞的 `start` 和 `stop`，用 `port` 检查子进程是否退出。重复启动返回原端口。状态目录上的独占锁防止两个入口同时发布同一身份。
- UxPlay 持有控制端口，向 Bonjour 注册 `_airplay._tcp` 和 `_raop._tcp`。Rust 入口用 `mdns-sd 0.22.1` 按设备标识解析前者，连通本机控制端口后才报告就绪。失败、停止和释放实例时回收子进程，Bonjour 随注册连接关闭而撤销服务。Crossglide 原有 UDP 发现仍由 agent 负责。[mdns-sd 源包与许可（MIT 或 Apache-2.0）](https://crates.io/crates/mdns-sd/0.22.1)
- 配对使用 UxPlay 的 `-pin -reg -key`，对应 `/pair-pin-start`、`/pair-setup-pin` 和 `/pair-verify`。本次用 `-vs 0 -as 0` 关闭播放。后续接收首帧可使用同版本的 `-vrtp`，它将镜像会话解密后的 H.264/H.265 编码视频交给 GStreamer RTP 输出管线。[配对处理](https://github.com/FDH2/UxPlay/blob/v1.73.6/lib/raop.c) · [视频输出参数](https://github.com/FDH2/UxPlay/blob/v1.73.6/uxplay.1)
- Crossglide 的 Rust 入口沿用 GPL-2.0-only。UxPlay 主程序声明 GPL-3.0-or-later，本次通过命令行启动用户单独安装的可执行文件，仓库中没有打包 UxPlay 或其原生库。[UxPlay 主程序的许可声明](https://github.com/FDH2/UxPlay/blob/v1.73.6/uxplay.cpp) · [上游许可证](https://github.com/FDH2/UxPlay/blob/v1.73.6/LICENSE)

## 本机记录

2026-12-02，在 Apple M4 的 macOS 27.2.1（26B131）上，发送端与接收端位于同一台 Mac。以下路径相对于工作树。UxPlay 从标签 `v1.73.6` 构建在 `target/airplay-check/build/uxplay`，链接 GStreamer 1.28.9。验证环境将插件与缓存放在工作树的临时目录：

```sh
d="$PWD/target/airplay-check"
export GST_REGISTRY="$d/minimal.bin" GST_PLUGIN_SYSTEM_PATH_1_0="$d/plugins"
target/debug/crossglide-airplay start "$d/build/uxplay" "$d/state"
```

在另一终端用 `dns-sd -B _airplay._tcp local.` 持续浏览，用 `dns-sd -L Crossglide _airplay._tcp local.` 解析。以下为本机时间：

| 时间 | 操作 | 系统与接收端观察 |
| --- | --- | --- |
| 05:11:18 | 启动前浏览 | 列表中只有系统的 MacBook Air (2) |
| 05:15:11 | 启动 | 接口 1 和 11 分别报告同名 `Add`。解析到 TCP 64782，TXT 中有 `pw=true`。向该端口发送 `GET /info RTSP/1.0` 得到 `RTSP/1.0 200 OK`，响应中的名称为 Crossglide，型号为 AppleTV3,2 |
| 05:15:39 | Ctrl+C | 两个接口均报告 `Rmv`。本机 Python 套接字随后成功绑定 `0.0.0.0:64782` |
| 05:15:46 | 原目录重启 | 两个接口各报告一个 `Crossglide._airplay._tcp.local.`，端口变为 64878，TXT 的 `deviceid` 和 `pk` 与上次一致。`lsof -nP -iTCP:64878 -sTCP:LISTEN` 显示同一 UxPlay 进程持有 IPv4 和 IPv6 监听 |
| 05:16:47 | 再次停止 | 两个接口均报告 `Rmv` |

另一次运行中，本机通过 TCP 49204 发送 `POST /pair-pin-start RTSP/1.0`，收到 `RTSP/1.0 200 OK`。向 Rust 入口发送 `SIGTERM` 后退出码为 0，同一端口重新绑定成功。

**控制中心点选待验证。** 尝试读取控制中心时，System Events 返回 `osascript is not allowed assistive access. (-1719)`。本次无人值守会话未能观察“屏幕镜像”列表、点选设备或记录由系统点选触发的配对事件。上述请求由本机协议探针发起。首帧见 #12，扩展桌面见 #13。

## 启停和失败清理测试

`cargo test -p crossglide-airplay` 覆盖找不到可执行文件、进程在发布前退出、失败后释放状态锁。安装上述版本并允许 Bonjour 组播后，运行实机测试：

```sh
UXPLAY="$(command -v uxplay)" cargo test -p crossglide-airplay live_restart -- --ignored
```

该测试在真实服务已经发布后注入就绪检查失败，重新绑定原端口，再用同一实例完成两轮启动和停止，同时检查重复调用与第二实例争用。
