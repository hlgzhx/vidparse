<div align="center">

![vidparse](docs/logo.svg)

# vidparse

视频链接解析、预览、下载与转码平台

<p>
  <img src="https://img.shields.io/badge/version-v1.0-6366f1?style=flat-square" alt="version">
  <img src="https://img.shields.io/badge/license-GPL--3.0--or--later-a855f7?style=flat-square" alt="license">
  <img src="https://img.shields.io/badge/python-3.9%2B-3776ab?style=flat-square" alt="python">
  <img src="https://img.shields.io/badge/platform-Windows%20%7C%20Linux-0d9488?style=flat-square" alt="platform">
</p>

![界面截图](docs/screenshot.png)

</div>

vidparse 是一个可自托管的视频处理 Web 应用，使用 Flask 提供服务，通过 yt-dlp 和可选的 XHS-Downloader 解析视频链接，使用 imageio-ffmpeg 提供的 FFmpeg 执行音视频合并与转码。

支持从视频页面、短链接或分享文本中提取视频地址，并在同一界面完成流选择、预览、下载和转码。可直接部署于 Windows 或 Linux，无需 Docker，也无需单独安装系统级 FFmpeg。

## 目录

- [功能](#功能)
- [部署](#部署)
- [配置](#配置)
- [系统服务](#系统服务)
- [站点与解析引擎](#站点与解析引擎)
- [播放与下载](#播放与下载)
- [转码参数](#转码参数)
- [访问控制](#访问控制)
- [接口](#接口)
- [项目结构](#项目结构)
- [许可证](#许可证)

## 功能

| 功能 | 说明 |
| --- | --- |
| 链接解析 | 接受视频页面链接、短链接及包含链接的分享文本 |
| 流信息展示 | 展示可用流的分辨率、编码、码率及文件大小等信息，具体字段取决于解析结果 |
| 在线预览 | 优先直连源站 CDN；受防盗链限制时使用服务端中转，支持 DASH 分离音视频流的同步播放 |
| 直链与播放列表 | 复制媒体直链，或生成包含 Referer 配置的 `.m3u` 播放列表 |
| 下载 | 后台任务队列，显示进度、速度及预计剩余时间，支持分离音视频流合并 |
| 转码 | 配置输出容器、音视频编码、分辨率、帧率及音频码率等参数 |
| 浏览器登录态 | 支持读取 Chrome、Edge、Firefox 的 Cookie，用于需要登录态的解析请求 |
| 合集与播放列表 | 展开多分 P 视频或播放列表，选择条目后继续解析 |
| URL 参数入口 | 使用 `/?url=<URL 编码后的视频链接>` 预填解析地址 |

## 部署

### 运行环境

- Python 3.9 或更高版本。
- Windows 或 Linux。
- Git：安装可选的小红书解析引擎时使用。

以下命令均在项目根目录执行。

### Windows

在 PowerShell 中创建虚拟环境并安装依赖：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item config.example.env config.env
```

编辑 `config.env` 后启动：

```powershell
.\.venv\Scripts\python.exe app.py
```

也可运行项目根目录下的 `启动解析转码.bat`。该脚本读取 `config.env`，启动服务并打开浏览器；首次运行前仍需完成依赖安装。

### Linux

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
cp config.example.env config.env
```

编辑 `config.env` 后启动：

```bash
.venv/bin/python app.py
```

需要通过 systemd 管理时，使用[系统服务](#系统服务)中的安装脚本。

### 可选：小红书解析引擎

小红书解析依赖 [XHS-Downloader](https://github.com/JoeanAmier/XHS-Downloader)，不随本仓库分发。启用前需获取源码并安装其依赖：

```bash
git clone --depth 1 https://github.com/JoeanAmier/XHS-Downloader engine/xhs
```

Windows：

```powershell
.\.venv\Scripts\python.exe -m pip install -r engine/xhs/requirements.txt
```

Linux：

```bash
.venv/bin/python -m pip install -r engine/xhs/requirements.txt
```

### 首次启动

`VIDPARSE_PASS` 为空时，程序会生成随机口令，写入 `config.env` 并在启动日志中输出。访问地址以启动日志为准；默认仅监听 IPv6，端口为 `8848`，本机访问地址为 `http://[::1]:8848`。

## 配置

配置文件为 `config.env`，已列入 `.gitignore`。配置优先级为：**系统环境变量 > `config.env` > 程序默认值**。修改后需重启服务。

| 配置项 | 默认值 | 说明 |
| --- | --- | --- |
| `VIDPARSE_HOST` | `::` | 监听地址 |
| `VIDPARSE_PORT` | `8848` | 监听端口 |
| `VIDPARSE_V6ONLY` | `1` | IPv6 套接字是否仅接受 IPv6 连接；设为 `0` 时允许双栈，实际行为取决于操作系统支持 |
| `VIDPARSE_PASS` | 空 | 登录口令；未设置时自动生成 |
| `VIDPARSE_RELAY` | `1` | 是否启用媒体流中转；设为 `0` 时，`/s/` 中转接口返回 HTTP 410 |

常用监听配置：

| 访问范围 | `VIDPARSE_HOST` | `VIDPARSE_V6ONLY` |
| --- | --- | --- |
| 所有 IPv6 接口，仅接受 IPv6（默认） | `::` | `1` |
| 所有 IPv6 接口，同时接受 IPv4 | `::` | `0` |
| 所有 IPv4 接口 | `0.0.0.0` | 不适用 |
| 仅本机 IPv4 | `127.0.0.1` | 不适用 |
| 仅本机 IPv6 | `::1` | `1` |

也可通过环境变量临时覆盖配置。例如，在 Linux 中：

```bash
VIDPARSE_HOST=0.0.0.0 VIDPARSE_PORT=9000 .venv/bin/python app.py
```

## 系统服务

### Windows：计划任务

通过计划任务实现开机启动，无需安装额外的服务管理软件。

| 脚本 | 作用 |
| --- | --- |
| `deploy/windows/install-service.bat` | 提权后注册名为 `vidparse` 的计划任务，使用 `SYSTEM` 账户运行，配置开机启动及失败重启 |
| `deploy/windows/start-service.bat` | 启动任务 |
| `deploy/windows/stop-service.bat` | 停止任务 |
| `deploy/windows/uninstall-service.bat` | 删除任务，保留项目文件和下载目录 |

安装后任务立即启动，以隐藏窗口运行，日志追加至 `logs/service.log`。

在命令提示符中查看任务状态及日志：

```bat
schtasks /query /tn vidparse /fo list /v
type logs\service.log
```

### Linux：systemd

安装脚本负责创建虚拟环境、安装依赖并注册服务：

```bash
sudo bash deploy/linux/install.sh
```

脚本根据项目路径及 `sudo` 发起者的用户身份生成服务配置，写入 `/etc/systemd/system/vidparse.service`，并执行 `enable --now`。服务配置启用 `NoNewPrivileges`、`ProtectSystem=full` 和 `ProtectHome=read-only`，为项目目录配置写入权限。

```bash
systemctl status vidparse
journalctl -u vidparse -f
sudo systemctl restart vidparse
```

卸载服务：

```bash
sudo bash deploy/linux/uninstall.sh
```

## 站点与解析引擎

站点解析主要由上游引擎提供，本项目负责链接预处理、引擎集成及媒体处理。站点可用性取决于上游适配、网络环境、登录状态及平台访问限制。

| 站点 | 解析引擎 | 项目侧处理 |
| --- | --- | --- |
| 哔哩哔哩 | yt-dlp | DASH 分离音视频流预览 |
| 微博 | yt-dlp | 封面 Referer 校验及必要的中转 |
| 抖音、西瓜视频、YouTube、Vimeo、Twitch | yt-dlp | 通用解析流程 |
| 今日头条 | yt-dlp | 短链接规范化；无视频流时返回相应提示 |
| 小红书 | XHS-Downloader | 使用 FFmpeg 补充流的分辨率、编码及时长信息 |

其他站点的支持范围以 [yt-dlp 的站点列表](https://github.com/yt-dlp/yt-dlp/blob/master/supportedsites.md)及实际解析结果为准。

部分站点或清晰度需要有效 Cookie。读取浏览器登录态前，应完全退出对应浏览器，避免 Cookie 数据库被占用；可读取性仍受浏览器及系统的访问、加密机制影响。登录态仅用于访问当前账户已有权限的内容。

解析和下载均要求服务端能够访问目标站点。更新解析引擎后需重启服务；Windows 可使用 `更新引擎.bat`，Linux 可在虚拟环境中更新 yt-dlp：

```bash
.venv/bin/python -m pip install -U yt-dlp
```

## 播放与下载

下表中的“服务端”指运行 vidparse 的主机，“客户端”指浏览器或外部播放器。

| 方式 | 数据路径 | 说明 |
| --- | --- | --- |
| 媒体直链 | CDN → 客户端 | 客户端直接请求源站媒体，不经 vidparse 中转；受签名时效、请求头及源站访问策略限制 |
| 播放列表（`.m3u`） | CDN → 外部播放器 | 播放列表附带 Referer 配置；能否生效取决于播放器支持 |
| 在线预览 | CDN → 浏览器，或 CDN → 服务端 → 浏览器 | 优先直连；需要中转时占用服务端带宽 |
| 下载 | CDN → 服务端 | 下载到服务端，必要时合并音视频流，再由用户保存到客户端 |
| 转码后下载 | CDN → 服务端 → FFmpeg 输出文件 | 在服务端完成下载和转码，再由用户保存到客户端 |

媒体直链的有效期由源站决定，不保证长期可用。播放列表中的 Referer 指令格式为：

```text
#EXTVLCOPT:http-referrer=<视频页面地址>
```

使用 mpv 时可显式传入 Referer：

```bash
mpv --referrer="<视频页面地址>" "<媒体直链>"
```

## 转码参数

| 参数 | 可选项 |
| --- | --- |
| 视频容器 | MP4、MKV、MOV、WebM |
| 音频格式 | MP3、M4A、AAC、FLAC、WAV、Opus |
| 视频编码 | 保持原编码、H.264、H.265、AV1、VP9 |
| 分辨率 | 保持原样、1080p、720p、480p、360p；仅缩小，不放大 |
| 视频质量（CRF） | 18、20、23、26、28 |
| 帧率 | 保持原样、60、30、25 fps |
| 音轨 | 保持原音轨、AAC、MP3、Opus、移除音轨 |
| 音频码率 | 128–320 kbps |

任务先下载源流，再执行转码并保存输出文件。界面将下载阶段映射为总进度的 0–30%，转码阶段映射为 30–100%；转码进度通过 FFmpeg 的 `-progress` 输出计算。完成后可在任务列表中保存文件。

选择“保持原编码”时，无需重编码的视频流可直接复制到目标容器。服务端会调整部分不兼容的容器与编码组合，例如将 WebM 的 H.264 输出调整为 VP9、将 MP4 的 Opus 音轨调整为 AAC。纯音频流仅显示格式及码率选项。

## 访问控制

| 项目 | 行为 |
| --- | --- |
| 登录认证 | 使用统一口令登录，通过 `hmac.compare_digest` 比较口令 |
| 会话 | 有效期 7 天，Cookie 设置 `HttpOnly` 与 `SameSite=Lax` |
| 登录限流 | 同一 IP 连续失败 6 次后锁定 5 分钟 |
| 令牌访问 | `/s/<token>` 和 `/pl/<token>.m3u` 无需会话登录，持有有效令牌即可访问 |
| 媒体中转 | 使用 128 位随机令牌，有效期 2 小时，仅关联解析所得的媒体地址，不提供任意目标代理接口 |

服务默认使用 HTTP。对公网开放时，应通过 Nginx、Caddy 等反向代理配置 HTTPS，并按部署范围设置防火墙规则。媒体中转及播放列表 URL 中的令牌属于访问凭据，应避免公开传播。

## 接口

以下为接口概览；除登录及令牌访问接口外，调用需携带有效登录会话。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/login` | 通过表单提交口令 |
| GET | `/logout` | 退出登录 |
| POST | `/api/parse` | 提交 `{url, cookies?}`，返回媒体信息及流列表 |
| POST | `/api/download` | 提交 `{webpage_url, format_id, combine_audio}`，创建下载任务 |
| POST | `/api/transcode` | 提交 `{webpage_url, format_id, opts: {...}}`，创建转码任务 |
| GET | `/api/tasks` | 获取任务列表及阶段、进度、速度等信息 |
| POST | `/api/tasks/<id>/cancel` | 取消任务 |
| GET | `/api/file/<id>` | 获取已完成任务的输出文件 |
| GET | `/api/health` | 获取应用版本、引擎版本、站点数量及监听地址 |
| GET | `/s/<token>` | 中转媒体流，支持 Range 请求 |
| GET | `/pl/<token>.m3u` | 获取包含 Referer 配置的播放列表 |

表中的请求字段为简写，并非完整的 JSON 示例。

## 项目结构

```text
vidparse/
├── app.py                    # Web 服务、认证、任务调度及媒体中转
├── extractors.py             # 链接预处理与解析入口
├── xhs_engine.py             # XHS-Downloader 适配层
├── templates/                # 页面模板
├── engine/xhs/               # 可选的第三方引擎，不纳入版本库
├── deploy/
│   ├── vidparse.service      # systemd 服务模板
│   ├── linux/                # Linux 服务安装与卸载脚本
│   └── windows/              # Windows 计划任务管理脚本
├── docs/                     # Logo 与界面截图
├── downloads/                # 下载成品与临时文件，运行时创建
├── config.example.env        # 配置模板
├── requirements.txt
├── LICENSE
├── 启动解析转码.bat
└── 更新引擎.bat
```

## 许可证

本项目采用 [GNU GPL v3.0 或更新版本](LICENSE)（`GPL-3.0-or-later`）发布。
