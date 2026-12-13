# Multi-Function Downloader（原 OLdownloader）

**开源 · 完全免费 · 无需卡密。**

本项目已以 GNU AGPL-3.0 协议开源；[Releases](https://github.com/dirty1234dirty-dev/OLdownloader/releases/latest)
上的版本是**免费版**：免卡密、免激活、免注册，下载即可用。

## 这是什么

跨平台（Windows / Android）的高速下载管理器。HTTP 引擎会**先一次性分配好最终文件**，再由多个
worker 把各自的字节区间直接写入绝对地址，因此分段下载**完成即最终文件、零合并**——没有
`.part`、没有拼接、没有收尾改名。中断的下载会从一个小的二进制记录（`<output>.oldl`）续传，
该记录对远端文件的 `size|etag|lastModified` 做指纹校验，上游一变就不会续错。

引擎之上还有：M3U8/HLS 处理器、协议注册表＋站点解析层（内嵌 yt-dlp）、有并发上限的任务队列、
Fluent 风格的 PySide6 桌面界面、无界面的 `oldl` 命令行，以及纯 Java、带前台下载服务的
Android APK。同一个回环端口 HTTP/WebSocket 桥接把这条队列同时开放给内置的 MV3 浏览器扩展
（Chrome/Edge）与自带的网页控制台。

## 功能

- **分段多连接下载**：`Range: bytes=0-0` 探测后把 `[0, size)` 切成连续区段（默认 8 条连接、
  1–64 可调），每个 worker 以绝对地址写入共享的预分配文件。
- **零合并完成**：正在写入的文件*就是*最终文件——没有 `.part`、没有拼接、完成时不改名。
- **崩溃安全续传**：`<output>.oldl`（`OLDL1\0` 头、`<QQQ>` 三元组、`size|etag|lastModified`
  指纹）在每个退出路径落盘；指纹不符就强制从头开始。
- **动态负载均衡**：最慢的剩余区段若仍 ≥ 1 MiB 就对半切，每 200 ms 最多重切一次。
- **M3U8 / HLS**：master 档位选择、6 个并发分段、零合并路径、AES-128-CBC。
- **解析器注册表**：`http` / `m3u8` 协议，按 URL 分派；yt-dlp 与 ffmpeg **已内置**在 Windows 版，
  YouTube 等站点开箱可用；视频＋音频自动用内置 ffmpeg 合并。
- **解析快照**：添加任务前先解析，可选画质、只下视频／只下音频／两者合并。
- **五个持久状态**、**Fluent 风格界面**、**`oldl` 命令行**、**浏览器扩展与网页控制台**、
  **繁中／简中／英文／俄文**四语言。

## 下载

到 [Releases](https://github.com/dirty1234dirty-dev/OLdownloader/releases/latest)：

| 产物 | 平台 | 说明 |
|---|---|---|
| `Multi-Function-Downloader-Free.exe` | Windows 10/11 x64 | 单文件免安装（约 142 MB），内含 yt-dlp + ffmpeg，**无需卡密** |
| `OLdownloader.apk` | Android 5.0+ | 纯 Java，免 Gradle，侧载安装 |

## 从源码构建

```sh
pip install PySide6 PyInstaller aiohttp yt-dlp imageio-ffmpeg

python build/build_windows.py --check            # 13 项前置检查
python build/build_windows.py --onefile          # 商业版（卡密闸门开启）
python build/build_windows.py --onefile --free   # 免费版（闸门编译掉）
```

免费版只是同一棵源码树加上 `build/entry_free.py` 设置的 `OLDL_FREE_EDITION=1`，
其余每一行代码都相同。详见 [`docs/BUILD.md`](docs/BUILD.md)。

## 授权

AGPL-3.0，见 [`LICENSE`](LICENSE)。第三方组件与其授权列在 [`NOTICE`](NOTICE)。

## 产品

Multi-Function Downloader 属于 **Orbit Logic** 产品线。

- 产品网站：<https://dirty1234dirty-dev.github.io/OrbitLogic/>
- 商店：<https://olithm.com/>
