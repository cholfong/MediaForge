# 第三方组件与来源说明

本工具的界面、命令行封装、格式识别、元数据合并与完整性验证代码位于 `converter_*.py`。
解密与底层媒体标签能力来自以下开源项目。本目录内保留了相应源码或其子集，以及许可文本（`licenses/`、各包自带文件）。

| 组件 | 版本 / 来源 | 用途 | 许可 |
|---|---|---|---|
| qmdec | Ethan77-d/qmdec — https://github.com/Ethan77-d/qmdec | QQ 音乐 MusicEx 文件结构、RC4 解密、登录进程 Cookie / ekey 接口；本目录 `vendor/qmdec/` 为其最小相关模块 | MIT（据上游 README 的 License 段；随包未含独立 LICENSE 文件） |
| music-geshizhuanhuan | HRuiCcc/music-geshizhuanhuan — https://github.com/HRuiCcc/music-geshizhuanhuan | 各平台解密器调度与格式实现；本目录 `vendor/music_unlock/`、`vendor/assets/` 为所需部分 | MIT，`licenses/music-geshizhuanhuan.LICENSE.txt` |
| libtakiyasha | 2.1.1.post1（作者 nukemiko，PyPI 发布） | QMC 系列 HardenedRC4 等解密组件；`vendor/libtakiyasha/` | MIT，`licenses/libtakiyasha.LICENSE.txt` |
| mutagen | 1.48.1（quodlibet/mutagen，PyPI 发布） | FLAC / MP3 / MP4 / OGG / WAVE / AIFF 标签写入；`vendor/mutagen/` | GPL-2.0-or-later，`licenses/mutagen.COPYING.txt` |
| pyaes | 1.6.1（Richard Moore，PyPI 发布） | AES 基础实现 | MIT，`licenses/pyaes.LICENSE.txt` |
| PyCryptodome | 4.8.1（PyPI 发布） | 网易云 NCM 等 AES 解密；`vendor/Crypto/` | BSD-2-Clause / Unlicense / MIT，`licenses/pycryptodome.LICENSE.rst` |
| Pillow | 13.0.0（仅制作应用图标时使用，运行时界面不依赖它） | 生成 assets 中的图标 PNG/ICO | MIT-CMU |
| Python | 3.12.8（PSF 发布） | `python/` 内的独立运行时（标准库、Tcl/Tk），使整个文件夹可迁移 | PSF-2.0，`python/LICENSE.txt`；Tcl/Tk 许可见 `python/tcl/` |
| FFmpeg / ffprobe 静态构建 | 7.1.1-essentials_build（gyan.dev 构建；上游 https://ffmpeg.org ，源码下载见 https://ffmpeg.org/download.html ） | 仅当用户显式选择转码为 FLAC/WAV/AIFF/ALAC/MP3/AAC/OGG/OPUS 时由 `vendor/ffmpeg/ffmpeg.exe` 调用；ffprobe 用于开发验证。解密、默认原样保留与标签写入不调用它。本目录 ffmpeg.exe / ffprobe.exe 为未修改的上游静态构建 | GPL-3.0-or-later（该构建启用 `--enable-gpl --enable-version3`）；许可全文 `licenses/ffmpeg.GPLv3.LICENSE.txt`，上游说明 `licenses/ffmpeg.README.txt` |

上游解密算法与密钥表归各项目作者所有；酷狗密钥表、网易云/QQ 接口常量等由 `music_unlock`、`libtakiyasha` 组件携带，未另行改写。若再次分发本目录，请保留本说明及 `licenses/`。上游项目的许可证以各自仓库及所附文本为准；若将本工具用于商业再分发，请自行复核所有组件的许可兼容性（特别是 mutagen 的 GPL 条款）。

FFmpeg 是独立的命令行程序，由本工具以子进程方式调用，不链接进本程序。重新分发整个目录时请随附 FFmpeg 的许可证与来源说明，并遵守 GPL 对相关可执行文件的再分发要求（对应源码获取方式见 https://ffmpeg.org/download.html ）。

本工具不包含、不下载任何音乐文件；用户处理自己电脑上的文件并自行承担内容合规责任。

界面页眉使用的 QQ 音乐、网易云音乐、酷狗音乐、酷我音乐四枚小型彩色图标，取自开源图标资源仓库 `luestr/IconResource` 的 `App_icon/120px` 对应文件（QQMusic、NeteaseCloudMusic、KuGou、Kuwo），仅用于标识软件支持的平台，相关商标和标识的权利归各平台所有；本应用不表示与这些平台存在官方合作或背书。图标在本应用内被裁成圆角并缩小为 18px 使用。
