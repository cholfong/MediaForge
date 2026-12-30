"""音乐解密 / 无损转存核心。

设计原则：
* 只移除平台加密壳，不做有损转码，不重采样，不改变音频帧。
* 解密后的音频先流式写入临时文件，再写入标签，最后原子替换为正式文件。
* 元数据在线匹配失败不影响音频转换；错误信息会说明原因和下一步。
"""
from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

ROOT = Path(__file__).resolve().parent
TOP_DIR = ROOT.parent
# app\ 是随程序一起移动的运行时目录；这里只放程序、运行时和依赖。
# 转换结果、缓存和验证报告统一放在同级的 generated-data\，该目录可以整体删除，
# 程序下次启动时会按需重建。路径全部相对本文件定位，搬移或解压到别处不依赖盘符。
GENERATED_DATA_DIR = TOP_DIR / "generated-data"
DEFAULT_OUTPUT_DIR = GENERATED_DATA_DIR / "output"
GENERATED_APP_DATA_DIR = GENERATED_DATA_DIR / "data"
VENDOR = ROOT / "vendor"
if str(VENDOR) not in sys.path:
    sys.path.insert(0, str(VENDOR))

# 延迟/容错导入：界面启动时若缺少某个解码库，仍可给出可读的错误。
IMPORT_ERROR: str | None = None
try:
    import pyaes  # noqa: F401
    import mutagen
    from mutagen.flac import FLAC, Picture
    from mutagen.id3 import ID3, APIC, TIT2, TPE1, TALB, TPE2, TDRC, TRCK, TPOS, TCON, USLT
    from mutagen.mp3 import MP3
    from mutagen.mp4 import MP4, MP4Cover
    from mutagen.oggvorbis import OggVorbis
    from mutagen.oggopus import OggOpus
    from mutagen.wave import WAVE
    from mutagen.aiff import AIFF
    from mutagen.wavpack import WavPack
    from mutagen.trueaudio import TrueAudio
    from mutagen.apev2 import APEBinaryValue
    from mutagen.aac import AAC
    import qmdec.auth as qm_auth
    import qmdec.crypto as qm_crypto
    import qmdec.musicex as qm_musicex
    from libtakiyasha.qmc import HardenedRC4
    from music_unlock.formats import pick_decoder, DecodeOptions
except Exception as _exc:  # pragma: no cover - 环境诊断用
    IMPORT_ERROR = f"{type(_exc).__name__}: {_exc}"

def _choose_app_data_dir() -> Path:
    """选择一个实际可写的数据目录。

    便携/受限环境中用户主目录可能不可写；此时不要在首次获取 ekey 后
    因为无法写缓存而把已经成功取得的结果丢掉。
    """
    candidates: list[Path] = []
    override = os.environ.get("MUSIC_CONVERTER_HOME")
    if override:
        candidates.append(Path(override).expanduser())
    # 便携目录优先：设置、ekeys 缓存与输出文件都留在程序旁边，整个文件夹可直接搬走。
    # 若程序所在的磁盘只读，再回退到用户目录，界面仍可使用。
    candidates.append(GENERATED_APP_DATA_DIR)
    candidates.append(Path.home() / ".music-converter")
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        candidates.append(Path(local_app_data) / "MusicConverter")
    candidates.append(TOP_DIR / "data")
    for candidate in candidates:
        try:
            candidate.mkdir(parents=True, exist_ok=True)
        except OSError:
            continue
        # 不用 tempfile.TemporaryFile 探测：若目录存在但不可写，
        # tempfile 内部会忽略 PermissionError 并长时间重试随机文件名。
        probe = candidate / f".write_test_{os.getpid()}_{time.monotonic_ns()}"
        try:
            with open(probe, "xb"):
                pass
        except OSError:
            continue
        try:
            probe.unlink()
        except OSError:
            pass
        return candidate
    # 都不可写时保留首选路径；后续错误信息会指出具体原因。
    return candidates[0]


APP_DATA = _choose_app_data_dir()
EKEY_DIR = APP_DATA / "ekeys"
if IMPORT_ERROR is None:
    try:
        qm_musicex.EKEY_CACHE_DIR = EKEY_DIR
    except Exception:
        pass

CHUNK = 1_024_000  # 5120 * 200，兼顾 RC4 变体偏移与 IO 效率

QQ_V2_EXTS = {
    ".mflac", ".mflac0", ".mgg", ".mgg0", ".mgg1", ".mggl", ".mmp4",
    ".qmc0", ".qmc2", ".qmc3", ".qmc4", ".qmc6", ".qmc8", ".qmcflac", ".qmcogg",
}
QQ_V1_EXTS = {".tkm", ".6d3461", ".6d7033", ".6f6767", ".776176", ".666c6163",
              ".bkcape", ".bkcflac", ".bkcm4a", ".bkcmp3", ".bkcogg", ".bkcwav", ".bkcwma"}
KG_EXTS = {".kgm", ".kgma", ".vpr"}
PLAIN_EXTS = {".flac", ".mp3", ".aac", ".ogg", ".oga", ".opus", ".m4a", ".m4r", ".m4b", ".mp4", ".wav", ".aiff", ".aif", ".wv", ".tta"}
PLAIN_EXTS -= {".mmp4"}  # .mmp4 是 QQ 加密格式
# 只用于“选一个目标音频格式再转码”的其他常见音视频输入。保持普通音频
# 原有的无损直存路径不受影响；原始模式不支持的容器会要求用户选择输出格式。
EXTRA_INPUT_EXTS = {
    ".ac3", ".aifc", ".amr", ".ape", ".au", ".awb", ".caf", ".dff", ".dsf",
    ".dts", ".dtshd", ".mka", ".mp2", ".mpc", ".oma", ".ra", ".spx", ".tak",
    ".wma", ".w64", ".rf64",
    ".3g2", ".3ga", ".3gp", ".3gp2", ".3gpp", ".avi", ".flv", ".m2ts", ".m4v",
    ".mkv", ".mov", ".mpeg", ".mpg", ".mts", ".ogv", ".rm", ".rmvb", ".ts",
    ".vob", ".webm", ".wmv", ".adts",
}
INPUT_EXTS = (PLAIN_EXTS | EXTRA_INPUT_EXTS)

KIND_LABELS = {
    "qq": "QQ音乐加密音频", "ncm": "网易云 NCM", "kgm": "酷狗 KGM/VPR", "kwm": "酷我 KWM",
    "plain": "普通音频/视频",
}


class ConverterError(Exception):
    """可以直接展示给用户的错误。"""


@dataclass(frozen=True)
class OutputFormat:
    """一种目标音频格式。original 保留原字节；其它通过内置 FFmpeg 转码。"""
    key: str
    label: str
    extension: str
    container: str
    lossless: bool | None
    description: str
    args: tuple[str, ...] = ()


OUTPUT_FORMATS: tuple[OutputFormat, ...] = (
    OutputFormat("original", "原样保留（不转码）", "", "", None,
                 "只解密或整理标签，不改变原始音频编码与音频帧。"),
    OutputFormat("flac", "FLAC（无损）", ".flac", "flac", True,
                 "转成无损压缩 FLAC（适合从 WAV/AIFF/APE 等无损源转存）。",
                 ("-c:a", "flac", "-compression_level", "5")),
    OutputFormat("wav", "WAV（无损 24-bit PCM）", ".wav", "wav", True,
                 "转成未压缩 WAV；样本率/声道跟随源，量化到24-bit PCM。",
                 ("-c:a", "pcm_s24le")),
    OutputFormat("aiff", "AIFF（无损 24-bit PCM）", ".aiff", "aiff", True,
                 "转成未压缩 AIFF；样本率/声道跟随源，量化到24-bit PCM。",
                 ("-c:a", "pcm_s24be")),
    OutputFormat("alac", "M4A · ALAC（无损）", ".m4a", "m4a", True,
                 "转成 Apple Lossless（ALAC）封装在 M4A 中。",
                 ("-c:a", "alac", "-movflags", "+faststart")),
    OutputFormat("wavpack", "WavPack（无损）", ".wv", "wv", True,
                 "转成 WavPack 无损压缩，适合归档高解析度或无损源。",
                 ("-c:a", "wavpack", "-compression_level", "5")),
    OutputFormat("tta", "TTA（无损）", ".tta", "tta", True,
                 "转成 True Audio 无损压缩，单线程解码要求低。",
                 ("-c:a", "tta", "-compression_level", "5")),
    OutputFormat("mp3", "MP3（320 kbps）", ".mp3", "mp3", False,
                 "转成高码率 MP3（libmp3lame 320 kbps），有损压缩。",
                 ("-c:a", "libmp3lame", "-b:a", "320k", "-id3v2_version", "3")),
    OutputFormat("m4a_aac", "M4A · AAC（256 kbps）", ".m4a", "m4a", False,
                 "转成 AAC（256 kbps）并封装在 M4A 中，有损压缩。",
                 ("-c:a", "aac", "-b:a", "256k", "-movflags", "+faststart")),
    OutputFormat("aac", "AAC（ADTS · 256 kbps）", ".aac", "aac", False,
                 "转成原始 ADTS AAC（256 kbps），适合老设备或只接受 AAC 的播放器。",
                 ("-c:a", "aac", "-b:a", "256k", "-f", "adts")),
    OutputFormat("ogg", "OGG · Vorbis（高音质）", ".ogg", "ogg", False,
                 "转成 Ogg Vorbis（质量档6，约192 kbps），有损压缩。",
                 ("-c:a", "libvorbis", "-q:a", "6")),
    OutputFormat("opus", "OPUS（192 kbps）", ".opus", "opus", False,
                 "转成 Opus（192 kbps，48 kHz），有损压缩。",
                 ("-c:a", "libopus", "-b:a", "192k", "-ar", "48000")),
)
OUTPUT_FORMAT_BY_KEY = {item.key: item for item in OUTPUT_FORMATS}
DIRECT_CONTAINERS = {"flac", "mp3", "aac", "m4a", "mp4", "m4b", "ogg", "oga", "opus", "wav", "aiff", "aif", "wv", "tta"}
FFMPEG_EXE = Path(os.environ.get("MUSIC_CONVERTER_FFMPEG") or (VENDOR / "ffmpeg" / "ffmpeg.exe"))


@dataclass
class ConverterOptions:
    embed_lyrics: bool = True
    embed_cover: bool = True
    embed_tags: bool = True
    overwrite: bool = False
    online_metadata: bool = True
    use_sidecar: bool = True
    ekey: str | None = None
    cookie: str | None = None
    uin: str | None = None
    export_lyrics: bool = False
    delete_source: bool = False
    output_format: str = "original"


@dataclass
class TrackMeta:
    title: str = ""
    artist: str = ""
    album: str = ""
    albumartist: str = ""
    date: str = ""
    track: str = ""
    disc: str = ""
    genre: str = ""
    lyrics: str = ""
    cover: bytes | None = None
    lyric_source: str = ""
    cover_source: str = ""
    metadata_source: str = ""
    mid: str = ""


@dataclass
class ConversionReport:
    ok: bool = False
    source: str = ""
    output: str = ""
    input_kind: str = ""
    container: str = ""
    source_size: int = 0
    audio_size: int = 0
    output_size: int = 0
    audio_sha256: str = ""
    title: str = ""
    artist: str = ""
    album: str = ""
    lyric_source: str = ""
    cover_source: str = ""
    metadata_source: str = ""
    lyrics_embedded: bool = False
    cover_embedded: bool = False
    fields_embedded: list[str] = field(default_factory=list)
    audio_frames_untouched: bool | None = None
    flac_stream_md5_before: str = ""
    flac_stream_md5_after: str = ""
    elapsed: float = 0.0
    warnings: list[str] = field(default_factory=list)
    source_deleted: bool = False
    transcoded: bool = False
    target_format: str = ""
    target_label: str = ""
    error: str = ""
    log: str = ""


# ---------------------------------------------------------------------------
# 通用小工具
# ---------------------------------------------------------------------------

def human_size(n: int) -> str:
    x = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(x) < 1024 or unit == "TB":
            return f"{x:.0f} {unit}" if unit == "B" else f"{x:.2f} {unit}"
        x /= 1024.0
    return f"{n} B"


def _clean_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        value = "; ".join(str(v) for v in value if v is not None)
    return str(value).replace("\x00", "").strip()


def _suffix(path: Path) -> str:
    return path.suffix.lower()


def _is_qq_name(path: Path) -> bool:
    s = path.name.lower()
    return any(s.endswith(ext) for ext in QQ_V2_EXTS | QQ_V1_EXTS)


def detect_kind(path: Path) -> str:
    """根据扩展名和文件尾/文件头判断平台格式。"""
    if not path.is_file():
        raise ConverterError(f"找不到文件：{path}")
    ext = _suffix(path)
    size = path.stat().st_size
    if size < 16:
        raise ConverterError("文件过小，无法识别音频格式。")
    if ext == ".ncm":
        return "ncm"
    if ext in KG_EXTS:
        return "kgm"
    if ext == ".kwm":
        return "kwm"
    if ext in QQ_V2_EXTS or ext in QQ_V1_EXTS or _is_qq_name(path):
        return "qq"
    # 扩展名可能被重命名：读尾部标记再判断。
    try:
        with open(path, "rb") as f:
            f.seek(-8, 2)
            tail8 = f.read(8)
            f.seek(-4, 2)
            tail4 = f.read(4)
        if tail8 == b"musicex\x00" or tail4 in (b"QTag", b"STag"):
            return "qq"
        with open(path, "rb") as f:
            head = f.read(16)
        if head.startswith(b"CTENFDAM"):
            return "ncm"
    except OSError:
        pass
    if ext in PLAIN_EXTS or ext in EXTRA_INPUT_EXTS:
        return "plain"
    raise ConverterError(f"暂不识别的扩展名：{ext or '（无扩展名）'}")


def _sniff_container(data: bytes) -> str:
    if data.startswith(b"fLaC"):
        return "flac"
    if data.startswith(b"ID3") or (len(data) > 1 and data[0] == 0xFF and data[1] & 0xE0 == 0xE0):
        return "mp3"
    if data.startswith(b"OggS"):
        return "opus" if b"OpusHead" in data[:64] else "ogg"
    if data[4:8] == b"ftyp":
        return "m4a"
    if data[:4] == b"RIFF":
        return "wav"
    if data[:4] == b"FORM":
        return "aiff"
    return "bin"


CONTAINER_MIME = {"flac": "audio/flac", "mp3": "audio/mpeg", "aac": "audio/aac", "ogg": "audio/ogg", "opus": "audio/ogg", "m4a": "audio/mp4", "mp4": "audio/mp4", "wav": "audio/wav", "aiff": "audio/aiff", "wv": "audio/wavpack", "tta": "audio/tta"}
CONTAINER_EXTS = {"flac": ".flac", "mp3": ".mp3", "ogg": ".ogg", "opus": ".opus", "m4a": ".m4a", "mp4": ".mp4", "m4b": ".m4b", "wav": ".wav", "aiff": ".aiff", "wv": ".wv", "tta": ".tta", "aac": ".aac", "bin": ".bin"}


def _flac_frames(path: Path) -> tuple[int, int]:
    """返回 (帧起始偏移, 帧字节数)；格式不合法时抛错。"""
    with open(path, "rb") as f:
        if f.read(4) != b"fLaC":
            raise ConverterError("解密结果不是 FLAC（缺少 fLaC 文件头）")
        while True:
            h = f.read(4)
            if len(h) != 4:
                raise ConverterError("FLAC 元数据块被截断")
            last = bool(h[0] & 0x80)
            block_len = int.from_bytes(h[1:4], "big")
            if block_len > 64 * 1024 * 1024:
                raise ConverterError("FLAC 元数据块长度异常")
            f.seek(block_len, 1)
            if last:
                break
        off = f.tell()
    return off, path.stat().st_size - off


def flac_audio_sha256(path: Path) -> str:
    off, remain = _flac_frames(path)
    h = hashlib.sha256()
    with open(path, "rb") as f:
        f.seek(off)
        left = remain
        while left > 0:
            buf = f.read(min(CHUNK, left))
            if not buf:
                break
            h.update(buf)
            left -= len(buf)
    return h.hexdigest()


def _sniff_extension(container: str) -> str:
    return CONTAINER_EXTS.get(container, ".bin")


# ---------------------------------------------------------------------------
# QQ 音乐：ekey 获取 + MusicEx 流式解密
# ---------------------------------------------------------------------------

_QQ_SESSION_LOCK = threading.Lock()
_QQ_SESSION = {"checked": False, "cookie": "", "uin": "", "error": ""}


def _load_qq_session(opts: ConverterOptions, refresh: bool = False) -> tuple[str, str]:
    """获取 QQMusic 登录 cookie/uin：显式参数 > 环境变量 > 进程内存。"""
    if opts.cookie and opts.uin:
        return opts.cookie.strip(), opts.uin.strip()
    if os.environ.get("MUSIC_CONVERTER_COOKIE") and os.environ.get("MUSIC_CONVERTER_UIN"):
        return os.environ["MUSIC_CONVERTER_COOKIE"], os.environ["MUSIC_CONVERTER_UIN"]
    with _QQ_SESSION_LOCK:
        if refresh or not _QQ_SESSION["checked"]:
            _QQ_SESSION["checked"] = True
            _QQ_SESSION.update(cookie="", uin="", error="")
            try:
                info = qm_auth.extract_cookie_from_process()
                if info.get("ok"):
                    _QQ_SESSION["cookie"] = info.get("cookie", "")
                    _QQ_SESSION["uin"] = info.get("uin", "")
                else:
                    _QQ_SESSION["error"] = str(info.get("error", "QQ音乐登录信息不可用"))
            except Exception as e:
                _QQ_SESSION["error"] = f"{type(e).__name__}: {e}"
        return _QQ_SESSION["cookie"], _QQ_SESSION["uin"]


def _clean_ekey(raw: str | None) -> str | None:
    if not raw:
        return None
    s = "".join(str(raw).split())
    if not s:
        return None
    s += "=" * (-len(s) % 4)
    return s


def _ekey_file_cache_key(meta: dict) -> str:
    """缓存名同时包含歌曲 mid 与具体加密文件名（即具体音质）。

    同一首歌的母带、臻品、SQ、HQ 等文件的 ekey 可能不同，只用 song_mid
    会让不同音质互相污染。扩展名也保留，因为请求接口时文件名带扩展名。
    """
    mid = str(meta.get("song_mid") or "").strip()
    filename = Path(str(meta.get("filename") or "").replace("\\", "/")).name
    if not filename:
        return mid
    if not mid:
        return filename
    return f"{mid}__{filename}"


def _ekey_matches_source(source: Path | None, ekey: str) -> bool:
    """在真正解密前验证缓存密钥是否属于当前文件。

    只解前 64 字节。长 ekey 对应 MusicEx/QMCv2 的 HardenedRC4；旧式短 ekey
    不在这里强行判断，沿用原有行为。验证失败会重新获取，不会把错 key 用于
    整曲解密，也不会通过一个错的 ekey 覆盖其它音质的缓存。
    """
    if source is None:
        return True
    try:
        if not source.is_file():
            return True
        try:
            raw = base64.b64decode(ekey, validate=True)
        except Exception:
            raw = base64.urlsafe_b64decode(ekey)
        key = qm_crypto.derive_key(raw)
        if not key:
            return False
        if len(key) <= 300:
            return True
        with open(source, "rb") as f:
            head = f.read(64)
        plain = HardenedRC4(key).decrypt(head, 0)
        return _sniff_container(plain) != "bin"
    except Exception:
        return False


def _resolve_ekey(meta: dict, opts: ConverterOptions, warnings: list[str], source: Path | None = None) -> str:
    # 1) 明确传入的密钥（命令行 --ekey / 环境变量）
    explicit = _clean_ekey(opts.ekey or os.environ.get("MUSIC_CONVERTER_EKEY"))
    if explicit:
        return explicit
    # 2) 文件自身带的旧式 ekey
    embedded = _clean_ekey(meta.get("ekey"))
    if embedded:
        return embedded
    # 3) 持久缓存：先按歌曲+具体文件名（音质）查；旧版 song_mid 缓存只有在
    #    通过当前文件头部验证时才沿用，并顺手迁移为文件级缓存。
    song_mid = str(meta.get("song_mid") or "").strip()
    file_cache_key = _ekey_file_cache_key(meta)
    legacy_cache_key = song_mid or str(meta.get("filename") or "")
    cache_dir = EKEY_DIR
    if file_cache_key:
        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
            qm_musicex.EKEY_CACHE_DIR = cache_dir
            cached = qm_musicex._load_cached_ekey(file_cache_key)
            if cached and cached.strip():
                if _ekey_matches_source(source, cached.strip()):
                    return cached.strip()
                warnings.append(f"文件级缓存 {file_cache_key}.txt 与当前音频不匹配，已忽略并重新获取。")
        except Exception:
            pass
    # 旧缓存名称（song_mid）不再无条件信任：它可能是同曲其它音质的 key。
    legacy: str | None = None
    try:
        if legacy_cache_key:
            # 旧版本可能把缓存放在用户目录、LOCALAPPDATA、程序目录 data 或
            # qmdec 的 .config 目录（不同启动方式下解析结果并不相同）。
            # 对所有已知的旧位置都按同一个规则验证，而不是只信某一个目录。
            legacy_dirs = [
                cache_dir,
                GENERATED_APP_DATA_DIR / "ekeys",
                TOP_DIR / "data" / "ekeys",
                ROOT / "data" / "ekeys",
                Path.home() / ".music-converter" / "ekeys",
                Path.home() / ".config" / "qmdec" / "ekeys",
            ]
            local_app_data = os.environ.get("LOCALAPPDATA")
            if local_app_data:
                legacy_dirs.append(Path(local_app_data) / "MusicConverter" / "ekeys")
            seen_dirs: set[str] = set()
            for old_dir in legacy_dirs:
                try:
                    marker = os.path.normcase(str(old_dir.resolve()))
                except OSError:
                    marker = os.path.normcase(str(old_dir))
                if marker in seen_dirs:
                    continue
                seen_dirs.add(marker)
                old_path = old_dir / f"{legacy_cache_key}.txt"
                if not old_path.is_file():
                    continue
                try:
                    candidate = old_path.read_text(encoding="utf-8").strip()
                except OSError:
                    continue
                if not candidate:
                    continue
                if _ekey_matches_source(source, candidate):
                    legacy = candidate
                    break
                warnings.append(f"旧版 ekey 缓存 {legacy_cache_key}.txt（{old_dir}）不属于当前音质文件，已跳过，将重新获取正确密钥。")
            if legacy:
                if file_cache_key and file_cache_key != legacy_cache_key:
                    try:
                        (cache_dir / f"{file_cache_key}.txt").write_text(legacy.strip(), encoding="utf-8")
                    except Exception:
                        pass
                return legacy.strip()
    except Exception:
        pass
    # 4) 向 QQ 音乐接口请求 ekey。登录 cookie 会轮换，不能让进程第一次
    # 读到的旧 cookie 永久驻留；失败后刷新内存再试一次。
    explicit_session = bool((opts.cookie and opts.uin) or
                            (os.environ.get("MUSIC_CONVERTER_COOKIE") and os.environ.get("MUSIC_CONVERTER_UIN")))
    for attempt in range(1 if explicit_session else 2):
        cookie, uin = _load_qq_session(opts, refresh=attempt > 0)
        request_name = str(meta.get("filename") or "").strip()
        if not (cookie and uin and song_mid and request_name):
            if not cookie or not uin:
                with _QQ_SESSION_LOCK:
                    session_error = _QQ_SESSION.get("error", "")
                warnings.append(session_error or "未找到 QQ 音乐登录会话（请打开并登录 QQ 音乐电脑版）")
            continue
        try:
            qm_musicex.EKEY_CACHE_DIR = EKEY_DIR
            # 直接按当前文件的完整加密文件名请求，不复用 qmdec 只按 song_mid
            # 命中的旧缓存（同曲不同音质的 ekey 不同）。
            got = qm_musicex._fetch_ekey_from_api(song_mid, request_name, cookie, uin)
            if got and got.strip():
                got = got.strip()
                if file_cache_key:
                    try:
                        cache_dir.mkdir(parents=True, exist_ok=True)
                        (cache_dir / f"{file_cache_key}.txt").write_text(got, encoding="utf-8")
                    except Exception as e:
                        warnings.append(f"已取得密钥，但写入文件级缓存失败：{type(e).__name__}: {e}")
                return got
        except Exception as e:
            warnings.append(f"请求 QQ 音乐 ekey 出错：{type(e).__name__}: {e}")
    if not explicit_session:
        with _QQ_SESSION_LOCK:
            _QQ_SESSION["checked"] = False
    # 请求阶段抛出的异常（例如无法写缓存）比笼统的“网络未返回”
    # 更能说明真正原因，优先展示最后一条请求错误。
    error = warnings[-1] if warnings else (_QQ_SESSION.get("error") or "网络未返回 ekey")
    raise ConverterError(
        "这是新版 QQ 音乐 MusicEx 文件，需要该歌曲的 ekey 密钥才能解密。\n"
        "已尝试文件级本地缓存（按歌曲 + 具体音质校验）以及 QQ 音乐登录会话。\n"
        "新下载且尚未缓存的歌曲，需要登录并运行 QQ 音乐电脑版获取一次；成功后密钥会缓存，可离线、未登录转换。\n"
        f"自动获取失败原因：{error}\n"
        "也可以在同一行用命令行 --ekey <base64> 指定密钥，或设置环境变量 MUSIC_CONVERTER_EKEY。"
    )


MUSICEX_FLAC_TRAILER = bytes.fromhex("f000ff0f44444048463c360e55fff0")


def _musicex_real_audio_size(src: Path, ekey: str, parsed_size: int) -> int:
    """还原 QQ 音乐 MusicEx 音频区的真实长度。

    qmdec 的 ``audio_size`` 会预留文件倒数 16 字节（长度 + "musicex\\0"）。
    实测有两种 QQ 音乐客户端产物：
    * 音频一直写到声明 footer 前：真实长度为 ``parsed_size + 16``；
    * 新式 FLAC 变体：``parsed_size`` 后还有 1 字节 FLAC 帧 CRC，再接 15 字节
      固定标记 ``f000ff0f44444048463c360e55fff0``，然后才是 footer。
    不按这里的规则扩展，解码会在最后一帧报 ``invalid residual``。
    """
    total = src.stat().st_size
    if not (0 < parsed_size < total):
        return parsed_size
    try:
        try:
            raw = base64.b64decode(ekey, validate=True)
        except Exception:
            raw = base64.urlsafe_b64decode(ekey)
        key = qm_crypto.derive_key(raw)
        if len(key) <= 300:
            # 少见的短密钥走 legacy mask，不适用这里的 MusicEx RC4 尾部规则。
            return parsed_size
        with open(src, "rb") as f:
            f.seek(parsed_size)
            look = f.read(16)
        if len(look) != 16:
            return parsed_size
        plain = HardenedRC4(key).decrypt(look, parsed_size)
        if plain[1:16] == MUSICEX_FLAC_TRAILER:
            return parsed_size + 1
        if parsed_size + 16 <= total:
            return parsed_size + 16
    except Exception:
        # 校验只是决定尾部裁剪长度；失败时仍尝试库给出的边界。
        return parsed_size
    return parsed_size


def _stream_decrypt_qmc(src: Path, tmp_path: Path, ekey: str, audio_size: int,
                        progress: Callable | None) -> tuple[str, str]:
    """按偏移流式解密 QQ QMCv2/MusicEx。返回 (container, sha256)。"""
    try:
        raw = base64.b64decode(ekey, validate=True)
    except Exception:
        try:
            raw = base64.urlsafe_b64decode(ekey)
        except Exception:
            raise ConverterError("ekey 不是有效的 base64 文本。")
    try:
        key = qm_crypto.derive_key(raw)
    except Exception as e:
        raise ConverterError(f"ekey 派生解密密钥失败：{e}")
    if not key:
        raise ConverterError("ekey 无法派生出有效的 QMC 密钥（密钥可能已失效）。")
    if len(key) > 300:
        cipher = HardenedRC4(key)
        # 先解前 64 字节嗅探实际容器
        with open(src, "rb") as f:
            first = f.read(64)
        preview = cipher.decrypt(first, 0)
        container = _sniff_container(preview)
        total = int(audio_size)
        if total <= 0:
            raise ConverterError("无法读取加密文件的音频区长度。")
        h = hashlib.sha256()
        with open(src, "rb") as fin, open(tmp_path, "wb") as fout:
            offset = 0
            while offset < total:
                chunk = fin.read(min(CHUNK, total - offset))
                if not chunk:
                    raise ConverterError("加密文件在音频区被意外截断（文件可能不完整）。")
                plain = cipher.decrypt(chunk, offset)
                fout.write(plain)
                h.update(plain)
                offset += len(chunk)
                if progress:
                    progress(offset, total, f"正在解密音频 {offset / total * 100:.1f}%")
        return container, h.hexdigest()
    # 罕见的短密钥 legacy 变体：使用参考库的完整 QMCv2 解码路径。
    result = _reference_decode(src, "qq", opts_ekey=ekey)
    tmp_path.write_bytes(result.payload)
    return result.container, hashlib.sha256(result.payload).hexdigest()


@dataclass
class _RefResult:
    payload: bytes
    container: str
    tags: dict
    cover: bytes | None
    source: str


def _reference_decode(src: Path, kind: str, opts_ekey: str | None = None) -> _RefResult:
    try:
        dec = pick_decoder(src)
        if kind == "qq":
            options = DecodeOptions(ekey=opts_ekey) if opts_ekey else DecodeOptions()
        else:
            options = DecodeOptions()
        res = dec.decode(src, options)
        return _RefResult(bytes(res.payload), _clean_text(res.container).lower() or _sniff_container(bytes(res.payload[:64])),
                          dict(res.tags or {}), bytes(res.cover) if res.cover else None, _clean_text(getattr(res, "source", "")))
    except ConverterError:
        raise
    except MemoryError:
        raise ConverterError("解码时内存不足；请关闭其他大型程序后重试。")
    except Exception as e:
        msg = str(e).strip() or type(e).__name__
        raise ConverterError(f"解密失败：{type(e).__name__}: {msg}")


# ---------------------------------------------------------------------------
# 元数据：QQ 接口 / 网易云接口 / 本地 LRC 与封面
# ---------------------------------------------------------------------------

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
GENRES = {0: "流行", 1: "流行", 2: "摇滚", 3: "古典", 4: "民谣", 5: "爵士", 6: "电子",
          7: "嘻哈", 8: "R&B", 9: "乡村", 10: "轻音乐", 11: "影视原声", 12: "游戏",
          13: "动画", 14: "金属", 15: "纯音乐", 16: "古风", 17: "舞曲", 18: "另类",
          19: "有声"}


def _http_get(url: str, timeout: float = 12.0, referer: str = "https://y.qq.com/") -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": referer})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _http_json(url: str, timeout: float = 12.0) -> dict:
    return json.loads(_http_get(url, timeout=timeout).decode("utf-8", errors="replace"))


def _qq_api_post(payload: dict, timeout: float = 12.0) -> dict:
    req = urllib.request.Request("https://u.y.qq.com/cgi-bin/musicu.fcg",
                                 data=json.dumps(payload, ensure_ascii=False).encode("utf-8"), method="POST",
                                 headers={"User-Agent": "Mozilla/5.0 QQMusic/21", "Content-Type": "application/json",
                                          "Referer": "https://y.qq.com/"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def qq_search_mid(keyword: str) -> str:
    try:
        j = _http_json("https://c.y.qq.com/soso/fcgi-bin/client_search_cp?" +
                       urllib.parse.urlencode({"w": keyword, "format": "json", "n": 3, "p": 1}))
        songs = (j.get("data") or {}).get("song", {}).get("list") or []
        for s in songs:
            mid = s.get("songmid") or s.get("mid") or ""
            if mid:
                return str(mid)
    except Exception:
        pass
    return ""


def qq_track_detail(mid: str) -> dict | None:
    """返回规整后的曲目信息（QQ音乐公开接口）。"""
    if not mid:
        return None
    try:
        j = _http_json("https://c.y.qq.com/v8/fcg-bin/fcg_play_single_song.fcg?" +
                       urllib.parse.urlencode({"songmid": mid, "platform": "yqq", "format": "json"}))
        arr = j.get("data") or []
        if isinstance(arr, dict):
            arr = [arr]
        if not arr:
            return None
        t = arr[0]
        singer = t.get("singer") or []
        artists = [str(s.get("name", "")).strip() for s in singer if isinstance(s, dict) and s.get("name")]
        album = t.get("album") or {}
        date = _clean_text(t.get("time_public") or album.get("time_public") or "")
        date = date[:10] if len(date) >= 10 else date
        # index_cd / index_album 都可能是 0 基
        idx_cd = t.get("index_cd")
        idx_album = t.get("index_album")
        disc = str(int(idx_cd) + 1) if isinstance(idx_cd, (int, float)) and idx_cd >= 0 else "1"
        track = str(int(idx_album) + 1) if isinstance(idx_album, (int, float)) and idx_album >= 0 else ""
        genre_code = t.get("genre")
        genre = GENRES.get(genre_code, "") if isinstance(genre_code, int) else _clean_text(genre_code)
        return {"title": _clean_text(t.get("name") or t.get("title", "")), "artist": "; ".join(artists),
                "album": _clean_text(album.get("name", "")), "date": date, "track": track,
                "disc": disc, "genre": genre, "mid": mid}
    except Exception:
        pass
    try:
        payload = {"comm": {"ct": 24, "cv": 0, "format": "json", "uin": 0},
                   "req": {"module": "music.trackInfo.UniformRuleCtrl", "method": "CgiGetTrackInfo",
                           "param": {"types": [0], "mids": [mid]}}}
        j = _qq_api_post(payload)
        tracks = ((j.get("req") or {}).get("data") or {}).get("tracks") or []
        if not tracks:
            return None
        t = tracks[0]
        artists = [str(s.get("name", "")).strip() for s in (t.get("singer") or []) if isinstance(s, dict)]
        album = t.get("album") or {}
        date = _clean_text(t.get("time_public") or "")
        return {"title": _clean_text(t.get("name") or t.get("title", "")), "artist": "; ".join(artists),
                "album": _clean_text(album.get("name", "")), "date": date[:10],
                "track": str((t.get("index_album") or 0) + 1) if isinstance(t.get("index_album"), int) else "",
                "disc": str((t.get("index_cd") or 0) + 1) if isinstance(t.get("index_cd"), int) else "1",
                "genre": GENRES.get(t.get("genre"), ""), "mid": mid}
    except Exception:
        return None


def qq_lyrics(mid: str) -> str:
    if not mid:
        return ""
    try:
        payload = {"comm": {"ct": 24, "cv": 0, "format": "json", "uin": 0},
                   "req_1": {"module": "music.musichallSong.PlayLyricInfo", "method": "GetPlayLyricInfo",
                             "param": {"songMID": mid, "songID": 0}}}
        j = _qq_api_post(payload)
        data = ((j.get("req_1") or {}).get("data") or {})
        b64 = data.get("lyric", "")
        if b64:
            text = base64.b64decode(b64).decode("utf-8", errors="replace")
            return _clean_lyrics(text)
    except Exception:
        pass
    return ""


def qq_cover(album_mid: str) -> bytes:
    for size in (500, 800, 300):
        if not album_mid:
            break
        url = f"https://y.gtimg.cn/music/photo_new/T002R{size}x{size}M000{album_mid}.jpg"
        try:
            data = _http_get(url)
            if len(data) > 500 and (data.startswith(b"\xff\xd8") or data.startswith(b"\x89PNG")):
                return data
        except Exception:
            continue
    return b""


def _clean_lyrics(text: str) -> str:
    text = html.unescape(text or "").replace("\r\n", "\n").replace("\r", "\n").strip("\ufeff \n\t")
    if not text or text in ("[00:00.00]暂无歌词", "暂无歌词"):
        return ""
    # 纯占位歌词不算有效歌词
    stripped = re.sub(r"\[[^\]]*\]", "", text).strip()
    if not stripped:
        return ""
    return text + "\n"


def netease_id_from_search(keyword: str) -> str:
    try:
        url = "https://music.163.com/api/search/get?" + urllib.parse.urlencode(
            {"s": keyword, "type": 1, "limit": 3, "offset": 0})
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": "https://music.163.com/"})
        with urllib.request.urlopen(req, timeout=12) as resp:
            j = json.loads(resp.read().decode("utf-8", errors="replace"))
        songs = (j.get("result") or {}).get("songs") or []
        return str(songs[0].get("id")) if songs and songs[0].get("id") else ""
    except Exception:
        return ""


def netease_lyrics(music_id: str) -> str:
    if not music_id:
        return ""
    try:
        req = urllib.request.Request(
            f"https://music.163.com/api/song/lyric?id={urllib.parse.quote(str(music_id))}&lv=-1&kv=-1&tv=-1",
            headers={"User-Agent": UA, "Referer": "https://music.163.com/"})
        with urllib.request.urlopen(req, timeout=12) as resp:
            j = json.loads(resp.read().decode("utf-8", errors="replace"))
        return _clean_lyrics((j.get("lrc") or {}).get("lyric", ""))
    except Exception:
        return ""


def strip_media_suffixes(stem: str) -> str:
    """去掉 QQ 下载名尾部的 _EM/_QM 等标记，保留“歌手 - 歌名”。"""
    s = stem.strip()
    for _ in range(3):
        new = re.sub(r"(?i)(?:_(?:EM|QM|QMC\d*|KG|KW|KGM|KWM|VIP|HQ|SQ|FLAC|MP3|OGG|M4A|AAC|NCM|DOLBY|ATMOS|CV|PC))$", "", s).strip()
        if new == s:
            break
        s = new
    return s


def parse_media_stem(stem: str) -> tuple[str, str]:
    """从“歌手 - 歌名_EM”形式返回 (title, artist)。"""
    s = strip_media_suffixes(stem)
    m = re.match(r"^(.+?)\s+-\s+(.+)$", s)
    if m:
        return m.group(2).strip(), m.group(1).strip()
    return s, ""


def find_sidecar_lyrics(path: Path) -> str:
    stem = path.stem
    cleaned = clean_output_stem(stem)
    # 先精确匹配同名字幕，再兼容去掉 _EM/_QM 之后的文件
    candidates = [stem, cleaned]
    for base in candidates:
        for ext in (".lrc", ".LRC", ".Lrc"):
            p = path.with_name(base + ext)
            if p.is_file() and p.resolve() != path.resolve():
                text = decode_text_file(p)
                text = _clean_lyrics(text)
                if text:
                    return text
    return ""


def find_sidecar_cover(path: Path) -> bytes:
    stem = path.stem
    cleaned = clean_output_stem(stem)
    for base in (stem, cleaned):
        for ext in (".jpg", ".jpeg", ".png", ".webp", ".JPG", ".PNG"):
            p = path.with_name(base + ext)
            if p.is_file():
                data = p.read_bytes()
                if len(data) > 100:
                    return data
    return b""


def decode_text_file(path: Path) -> str:
    raw = path.read_bytes()
    # UTF-16 BOM
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        try:
            return raw.decode("utf-16")
        except Exception:
            pass
    for enc in ("utf-8-sig", "gb18030", "big5"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _merge_meta(meta: TrackMeta, decoded_tags: dict) -> None:
    # 普通音频已有标签也走这里：除了曲名/歌手/专辑，尽量保留年份、轨道号、歌词等。
    for key in ("title", "artist", "album", "albumartist", "date", "track", "disc", "genre", "lyrics"):
        if not getattr(meta, key):
            setattr(meta, key, _clean_text(decoded_tags.get(key)))


def enrich_media(path: Path, kind: str, container: str, decoded_tags: dict, decoded_cover: bytes | None,
                 ncm_meta: dict | None, qq_mid: str, opts: ConverterOptions) -> TrackMeta:
    """汇总嵌入的曲名/歌手/专辑/歌词/封面。网络失败不抛出，只体现在来源/空值。"""
    meta = TrackMeta()
    _merge_meta(meta, decoded_tags or {})
    if decoded_tags and any(decoded_tags.get(k) for k in ("title", "artist", "album", "albumartist", "date", "track", "disc", "genre")):
        meta.metadata_source = "原文件内嵌标签" if kind == "plain" else "平台文件内嵌标签"
    if meta.lyrics:
        meta.lyric_source = "原文件内嵌歌词" if kind == "plain" else "平台文件内嵌歌词"
    title_guess, artist_guess = parse_media_stem(path.stem)
    if not meta.title:
        meta.title = title_guess
    if not meta.artist:
        meta.artist = artist_guess

    # 网易云 NCM 的内嵌 metadata 较完整
    if ncm_meta:
        meta.metadata_source = "NCM 内嵌标签"
        if not meta.title:
            meta.title = _clean_text(ncm_meta.get("musicName", ""))
        if not meta.artist:
            artists = ncm_meta.get("artist") or []
            meta.artist = "; ".join(str(a[0]) for a in artists if isinstance(a, (list, tuple)) and a)
        if not meta.album:
            meta.album = _clean_text(ncm_meta.get("album", ""))
        if ncm_meta.get("album") and ncm_meta.get("musicId"):
            pass

    # QQ: 使用已知 songmid 取详情（title/artist/album/date/track/disc/genre）
    qq_detail = None
    if kind == "qq":
        if qq_mid and opts.online_metadata:
            qq_detail = qq_track_detail(qq_mid)
            if qq_detail:
                meta.metadata_source = "QQ音乐在线详情"
                for k in ("title", "artist", "album", "date", "track", "disc", "genre"):
                    v = _clean_text(qq_detail.get(k, ""))
                    if v:
                        setattr(meta, k, v)
                meta.mid = qq_mid
        if not qq_detail and opts.online_metadata and (meta.title or title_guess):
            kw = f"{artist_guess} {title_guess}".strip()
            found = qq_search_mid(kw)
            if found:
                qq_detail = qq_track_detail(found)
                if qq_detail:
                    meta.metadata_source = "QQ音乐在线搜索匹配"
                    for k in ("title", "artist", "album", "date", "track", "disc", "genre"):
                        v = _clean_text(qq_detail.get(k, ""))
                        if v:
                            setattr(meta, k, v)
                    meta.mid = found

    # 封面：已从平台解密出的内嵌封面优先
    if opts.embed_cover:
        if decoded_cover:
            meta.cover = decoded_cover
            meta.cover_source = "原文件内嵌封面" if kind == "plain" else "平台文件内嵌封面"
        elif opts.use_sidecar:
            side = find_sidecar_cover(path)
            if side:
                meta.cover = side
                meta.cover_source = "同目录封面图片"
        if not meta.cover and kind == "qq" and opts.online_metadata:
            # 歌曲详情第二次查询：封面依赖 albummid
            album_mid = ""
            if meta.mid:
                try:
                    j = _http_json("https://c.y.qq.com/v8/fcg-bin/fcg_play_single_song.fcg?" +
                                   urllib.parse.urlencode({"songmid": meta.mid, "platform": "yqq", "format": "json"}))
                    arr = j.get("data") or []
                    if arr:
                        album_mid = _clean_text((arr[0].get("album") or {}).get("mid", ""))
                except Exception:
                    album_mid = ""
            if album_mid:
                cover = qq_cover(album_mid)
                if cover:
                    meta.cover = cover
                    meta.cover_source = "QQ音乐在线封面"
        if not meta.cover and ncm_meta and opts.online_metadata:
            # NCM 部分文件不含封面，可尝试公开封面接口（失败无妨）
            pic = _clean_text(ncm_meta.get("albumPic", ""))
            if pic.startswith("http"):
                try:
                    data = _http_get(pic.replace("http://", "https://"))
                    if len(data) > 100:
                        meta.cover = data
                        meta.cover_source = "网易云在线封面"
                except Exception:
                    pass

    # 歌词：同目录侧车与在线歌词
    if opts.embed_lyrics:
        if opts.use_sidecar:
            text = find_sidecar_lyrics(path)
            if text:
                meta.lyrics = text
                meta.lyric_source = "同目录 LRC 歌词"
        if not meta.lyrics and opts.online_metadata:
            text = ""
            src = ""
            if kind == "qq" or (kind == "plain" and meta.title):
                if meta.mid or kind == "qq":
                    text = qq_lyrics(meta.mid or qq_search_mid(f"{meta.artist} {meta.title}".strip()))
                    src = "QQ音乐在线歌词"
                elif meta.title:
                    maybe = qq_search_mid(f"{meta.artist} {meta.title}".strip())
                    if maybe:
                        text = qq_lyrics(maybe)
                        src = "QQ音乐在线歌词"
            if not text:
                nid = str((ncm_meta or {}).get("musicId", "") or "")
                if not nid:
                    nid = netease_id_from_search(f"{meta.artist} {meta.title}".strip())
                if nid:
                    text = netease_lyrics(nid)
                    if text:
                        src = "网易云在线歌词"
            if text:
                meta.lyrics = text
                meta.lyric_source = src
    return meta


def parse_ncm_meta(path: Path) -> dict:
    """只解析 NCM 的元数据区（不读入音频）。失败返回 {}。"""
    try:
        from Crypto.Cipher import AES
        from Crypto.Util.Padding import unpad
        with open(path, "rb") as f:
            if f.read(8) != b"CTENFDAM":
                return {}
            f.seek(10)
            key_len = int.from_bytes(f.read(4), "little")
            if key_len < 0 or key_len > 16 * 1024 * 1024:
                return {}
            f.seek(key_len, 1)
            meta_len = int.from_bytes(f.read(4), "little")
            if meta_len <= 0 or meta_len > 16 * 1024 * 1024:
                return {}
            raw = f.read(meta_len)
        xor = bytes(b ^ 0x63 for b in raw)
        prefix = b"163 key(Don't modify):"
        if not xor.startswith(prefix):
            return {}
        blob = base64.b64decode(xor[len(prefix):])
        plain = unpad(AES.new(b"#14ljk_!\\]&0U<'(", AES.MODE_ECB).decrypt(blob), 16)
        return json.loads(plain[6:].decode("utf-8", "replace"))
    except Exception:
        return {}


# ---------------------------------------------------------------------------
# 标签写入：只改容器元数据，不触及音频数据
# ---------------------------------------------------------------------------

def _picture(data: bytes, mime: str = "") -> Picture:
    p = Picture()
    p.type = 3
    p.mime = mime or ("image/png" if data.startswith(b"\x89PNG") else "image/jpeg")
    p.desc = "Cover"
    p.data = data
    return p


def _id3_set(id3: ID3, meta: TrackMeta, opts: ConverterOptions) -> None:
    if opts.embed_tags:
        pairs = [("TIT2", meta.title), ("TPE1", meta.artist), ("TALB", meta.album),
                 ("TPE2", meta.albumartist or meta.artist), ("TDRC", meta.date),
                 ("TRCK", meta.track), ("TPOS", meta.disc), ("TCON", meta.genre)]
        for fid, value in pairs:
            if value:
                cls = {"TIT2": TIT2, "TPE1": TPE1, "TALB": TALB, "TPE2": TPE2, "TDRC": TDRC,
                       "TRCK": TRCK, "TPOS": TPOS, "TCON": TCON}[fid]
                id3.setall(fid, [cls(encoding=3, text=[value])])
    if opts.embed_lyrics and meta.lyrics:
        id3.setall("USLT", [USLT(encoding=3, lang="chi", desc="", text=meta.lyrics)])
    if opts.embed_cover and meta.cover:
        id3.setall("APIC", [APIC(encoding=3, mime="image/png" if meta.cover.startswith(b"\x89PNG") else "image/jpeg",
                                 type=3, desc="Cover", data=meta.cover)])


def embed_metadata(path: Path, container: str, meta: TrackMeta, opts: ConverterOptions) -> list[str]:
    """写入所有可用标签；返回实际写入字段列表。任何写入异常均抛出由上层决定。"""
    fields: list[str] = []
    if opts.embed_tags:
        for name in ("title", "artist", "album", "albumartist", "date", "track", "disc", "genre"):
            if getattr(meta, name):
                fields.append(name)
    if opts.embed_lyrics and meta.lyrics:
        fields.append("lyrics")
    if opts.embed_cover and meta.cover:
        fields.append("cover")
    if not fields:
        return []
    c = container.lower()
    if c in ("flac",):
        audio = FLAC(str(path))
        if opts.embed_tags:
            for k in ("title", "artist", "album", "albumartist", "date", "track", "disc", "genre"):
                v = getattr(meta, k)
                if v:
                    audio[k] = v
            if meta.artist and not meta.albumartist:
                audio["albumartist"] = meta.artist
        if opts.embed_lyrics and meta.lyrics:
            audio["LYRICS"] = meta.lyrics
            audio["UNSYNCEDLYRICS"] = meta.lyrics
        if opts.embed_cover and meta.cover:
            audio.clear_pictures()
            audio.add_picture(_picture(meta.cover))
        audio.save()
        return fields
    if c == "wv":
        # WavPack 常用 APEv2 标签；封面二进制值须以「文件名\0」开头。
        audio = WavPack(str(path))
        if audio.tags is None:
            audio.add_tags()
        t = audio.tags
        if opts.embed_tags:
            for name, key in (("title", "Title"), ("artist", "Artist"), ("album", "Album"),
                              ("albumartist", "Album Artist"), ("date", "Year"),
                              ("track", "Track"), ("disc", "Disc"), ("genre", "Genre")):
                value = getattr(meta, name)
                if value:
                    t[key] = value
            if meta.artist and not meta.albumartist:
                t["Album Artist"] = meta.artist
        if opts.embed_lyrics and meta.lyrics:
            t["Lyrics"] = meta.lyrics
        if opts.embed_cover and meta.cover:
            suffix = b"png" if meta.cover.startswith(b"\x89PNG") else b"jpg"
            t["Cover Art (Front)"] = APEBinaryValue(b"cover." + suffix + b"\x00" + meta.cover)
        audio.save()
        return fields
    if c == "tta":
        audio = TrueAudio(str(path))
        if audio.tags is None:
            audio.add_tags()
        _id3_set(audio.tags, meta, opts)
        try:
            audio.tags.update_to_v23()
        except Exception:
            pass
        audio.save()
        return fields
    if c == "mp3":
        try:
            id3 = ID3(str(path))
        except Exception:
            id3 = ID3()
        _id3_set(id3, meta, opts)
        try:
            id3.update_to_v23()
            id3.save(str(path), v2_version=3)
        except Exception:
            id3.save(str(path))
        return fields
    if c == "aac":
        # 原始 ADTS AAC 没有容器级标签区，按广泛支持的 ID3v2 头写入。
        try:
            id3 = ID3(str(path))
        except Exception:
            id3 = ID3()
        _id3_set(id3, meta, opts)
        try:
            id3.update_to_v23()
            id3.save(str(path), v2_version=3)
        except Exception:
            id3.save(str(path))
        return fields
    if c in ("m4a", "mp4", "m4b"):
        audio = MP4(str(path))
        if audio.tags is None:
            audio.add_tags()
        t = audio.tags
        if opts.embed_tags:
            if meta.title: t["\xa9nam"] = [meta.title]
            if meta.artist: t["\xa9ART"] = [meta.artist]
            if meta.album: t["\xa9alb"] = [meta.album]
            if meta.albumartist or meta.artist: t["aART"] = [meta.albumartist or meta.artist]
            if meta.date: t["\xa9day"] = [meta.date]
            if meta.genre: t["\xa9gen"] = [meta.genre]
            if meta.track:
                try: t["trkn"] = [(int(meta.track), 0)]
                except ValueError: pass
            if meta.disc:
                try: t["disk"] = [(int(meta.disc), 0)]
                except ValueError: pass
        if opts.embed_lyrics and meta.lyrics:
            t["\xa9lyr"] = [meta.lyrics]
        if opts.embed_cover and meta.cover:
            t["covr"] = [MP4Cover(meta.cover, imageformat=MP4Cover.FORMAT_PNG if meta.cover.startswith(b"\x89PNG") else MP4Cover.FORMAT_JPEG)]
        audio.save()
        return fields
    if c in ("ogg", "oga", "opus"):
        audio = OggVorbis(str(path)) if c in ("ogg", "oga") else OggOpus(str(path))
        if opts.embed_tags:
            for k in ("title", "artist", "album", "albumartist", "date", "track", "disc", "genre"):
                v = getattr(meta, k)
                if v:
                    audio[k] = [v]
            if meta.artist and not meta.albumartist:
                audio["albumartist"] = [meta.artist]
        if opts.embed_lyrics and meta.lyrics:
            audio["LYRICS"] = [meta.lyrics]
            audio["UNSYNCEDLYRICS"] = [meta.lyrics]
        if opts.embed_cover and meta.cover:
            audio["metadata_block_picture"] = [base64.b64encode(_picture(meta.cover).write()).decode("ascii")]
        audio.save()
        return fields
    if c in ("wav", "aiff"):
        audio = WAVE(str(path)) if c == "wav" else AIFF(str(path))
        try:
            audio.add_tags()
        except Exception:
            pass
        if audio.tags is None:
            raise ConverterError(f"{c.upper()} 文件没有可写的 ID3 标签区，无法嵌入元数据。")
        _id3_set(audio.tags, meta, opts)
        try:
            audio.tags.update_to_v23()
        except Exception:
            pass
        audio.save()
        return fields
    raise ConverterError(f"当前标签模块暂不支持 {container or '未知'} 容器的元数据写入（音频已解密，但未输出以免丢失标签）。")


def _read_plain_existing(path: Path) -> tuple[dict, bytes | None]:
    """尽量读取普通音频已有标签，用于仅补标签时保留它们。"""
    result: dict = {}
    cover = None

    def put(key: str, value) -> None:
        if value is None or result.get(key):
            return
        if isinstance(value, (list, tuple)):
            value = value[0] if value else ""
        text_value = _clean_text(str(value))
        if text_value:
            result[key] = text_value

    # Easy 接口对 FLAC / OGG / MP4 等有统一字段映射。
    try:
        easy = mutagen.File(str(path), easy=True)
        if easy is not None and easy.tags is not None:
            for k in ("title", "artist", "album", "albumartist", "date", "tracknumber", "discnumber", "genre", "lyrics"):
                try:
                    v = easy.tags.get(k)
                    if v:
                        put({"tracknumber": "track", "discnumber": "disc"}.get(k, k), v[0] if isinstance(v, list) else v)
                except Exception:
                    pass
    except Exception:
        pass

    def read_id3(id3: ID3) -> None:
        for frame_id, key in (("TIT2", "title"), ("TPE1", "artist"), ("TALB", "album"),
                              ("TPE2", "albumartist"), ("TDRC", "date"), ("TRCK", "track"),
                              ("TPOS", "disc"), ("TCON", "genre")):
            frame = id3.get(frame_id)
            values = getattr(frame, "text", None)
            if values:
                put(key, values[0])
        if not result.get("lyrics"):
            for frame in id3.getall("USLT"):
                put("lyrics", getattr(frame, "text", ""))

    # 原始 ADTS AAC 的 ID3v2 头不被 mutagen.File 自动识别，直接读 ID3。
    if path.suffix.lower() in (".aac", ".adts"):
        try:
            raw_aac = ID3(str(path))
            read_id3(raw_aac)
            apics = raw_aac.getall("APIC")
            if apics:
                cover = apics[0].data
        except Exception:
            pass

    raw = None
    try:
        raw = mutagen.File(str(path))
        if raw is not None and raw.tags is not None:
            tags = raw.tags
            # 各容器的歌词、年份、轨道号字段命名并不统一，按容器读原始标签补齐。
            if isinstance(raw, (OggVorbis, OggOpus, FLAC)):
                for key in ("title", "artist", "album", "albumartist", "date", "tracknumber", "track",
                            "discnumber", "disc", "genre", "lyrics", "unsyncedlyrics"):
                    try:
                        value = tags.get(key)
                        if value:
                            target_key = {"tracknumber": "track", "discnumber": "disc",
                                          "unsyncedlyrics": "lyrics"}.get(key, key)
                            if key == "lyrics" and result.get("lyrics"):
                                continue
                            put(target_key, value[0] if isinstance(value, list) else value)
                    except Exception:
                        pass
            elif isinstance(raw, WavPack):
                for name, key in (("Title", "title"), ("Artist", "artist"), ("Album", "album"),
                                  ("Album Artist", "albumartist"), ("Year", "date"), ("Track", "track"),
                                  ("Disc", "disc"), ("Genre", "genre"), ("Lyrics", "lyrics")):
                    try:
                        put(key, tags.get(name))
                    except Exception:
                        pass
            elif type(raw).__name__ == "MP4":
                for name, key in (("\xa9nam", "title"), ("\xa9ART", "artist"), ("\xa9alb", "album"),
                                  ("aART", "albumartist"), ("\xa9day", "date"), ("\xa9gen", "genre"),
                                  ("\xa9lyr", "lyrics")):
                    try:
                        put(key, tags.get(name))
                    except Exception:
                        pass
                for name, key in (("trkn", "track"), ("disk", "disc")):
                    try:
                        value = tags.get(name)
                        if value and isinstance(value[0], tuple):
                            put(key, str(value[0][0]))
                    except Exception:
                        pass
            elif hasattr(tags, "get") and "TIT2" in tags:
                read_id3(tags)
            # 封面与音频帧分开读取。
            if isinstance(raw, FLAC):
                cover = raw.pictures[0].data if raw.pictures else None
            else:
                apics = tags.getall("APIC") if hasattr(tags, "getall") else []
                if apics:
                    cover = apics[0].data
                elif "covr" in tags and tags["covr"]:
                    cover = bytes(tags["covr"][0])
                elif hasattr(tags, "get") and "metadata_block_picture" in tags:
                    cover = Picture(base64.b64decode(tags["metadata_block_picture"][0])).data
                elif hasattr(tags, "get") and "Cover Art (Front)" in tags:
                    value = tags["Cover Art (Front)"].value
                    _name, sep, picture = value.partition(b"\x00")
                    if sep and picture:
                        cover = picture
    except Exception:
        pass
    return result, cover


def _set_plain_container(path: Path) -> str:
    ext = path.suffix.lower().lstrip(".")
    alias = {"oga": "ogg", "aif": "aiff", "m4r": "m4a"}
    return alias.get(ext, ext)


def _media_duration(path: Path) -> float:
    """尽量读取时长，仅用于给转码进度一个分母；读不到不影响转码。"""
    try:
        f = mutagen.File(str(path), easy=False)
        length = float(getattr(getattr(f, "info", None), "length", 0) or 0)
        return length if length > 0 else 0.0
    except Exception:
        return 0.0


def _copy_file_with_hash(src: Path, dst: Path, progress: Callable | None = None) -> str:
    """分块复制普通音频并同时计算整文件 SHA-256，避免把大文件读入内存两次。"""
    total = max(1, src.stat().st_size)
    done = 0
    digest = hashlib.sha256()
    with src.open("rb") as fin, dst.open("wb") as fout:
        while True:
            chunk = fin.read(1024 * 1024)
            if not chunk:
                break
            fout.write(chunk)
            digest.update(chunk)
            done += len(chunk)
            if progress:
                progress(done, total, f"正在读取原始文件 {done / total * 100:.1f}%")
    return digest.hexdigest()


def _transcode_audio(src: Path, dst: Path, spec: OutputFormat, progress: Callable | None) -> None:
    """用随包 FFmpeg 重新编码第一个音频流，失败时抛出可读错误。

    目标格式/容器全部显式指定；不把视频、字幕或数据流写进音频输出。
    标签与封面稍后由 mutagen 统一写入，避免 FFmpeg 与标签库的格式差异。
    """
    if spec.key == "original":
        raise ConverterError("内部错误：原样保留模式不应调用转码。")
    if not FFMPEG_EXE.is_file():
        raise ConverterError("找不到内置 FFmpeg 转码引擎。请确认 app/vendor/ffmpeg/ffmpeg.exe 完整，或重新解压完整程序文件夹。")
    cmd = [str(FFMPEG_EXE), "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
           "-progress", "pipe:1", "-nostats", "-i", str(src), "-map", "0:a:0",
           "-vn", "-sn", "-dn", "-map_metadata", "-1", "-map_chapters", "-1",
           *spec.args, str(dst)]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, text=True, encoding="utf-8",
                                errors="replace", bufsize=1, creationflags=flags)
    except OSError as exc:
        raise ConverterError(f"无法启动内置 FFmpeg：{exc}") from exc
    duration = _media_duration(src)
    error_lines: list[str] = []
    last_cur = -1
    try:
        assert proc.stdout is not None
        for raw_line in proc.stdout:
            line = raw_line.strip()
            if not line:
                continue
            if line.startswith(("out_time_us=", "out_time_ms=")):
                try:
                    # FFmpeg 的 out_time_ms 历史上实际以微秒为单位，两键同值。
                    cur = int(line.split("=", 1)[1]) / 1_000_000.0
                except (ValueError, IndexError):
                    continue
                if cur < 0:
                    continue
                display_cur = int(cur * 10)
                if display_cur == last_cur:
                    continue
                last_cur = display_cur
                if progress:
                    if duration > 0:
                        cur = min(cur, duration)
                        progress(int(cur * 1000), int(duration * 1000),
                                 f"正在转码为 {spec.label} {cur / duration * 100:.1f}%")
                    else:
                        progress(0, 1, f"正在转码为 {spec.label} · 已处理 {cur:.1f} 秒")
            elif line.startswith(("progress=", "out_time=", "frame=", "fps=", "stream_", "bitrate=", "total_size=", "dup_frames=", "drop_frames=", "speed=")):
                continue
            else:
                error_lines.append(line)
                if len(error_lines) > 24:
                    error_lines.pop(0)
        rc = proc.wait()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
        raise
    if rc != 0 or not dst.exists() or dst.stat().st_size <= 0:
        detail = "\n".join(error_lines[-10:]).strip()
        if len(detail) > 1200:
            detail = detail[-1200:]
        msg = f"FFmpeg 转码为 {spec.label} 失败（退出码 {rc}）。输入可能损坏、无音轨或编码不受支持。"
        if detail:
            msg += "\n" + detail
        raise ConverterError(msg)
    if progress:
        progress(1, 1, f"已转码为 {spec.label}")


# ---------------------------------------------------------------------------
# 主入口：convert_file
# ---------------------------------------------------------------------------

_basename_counter_lock = threading.Lock()


def clean_output_stem(stem: str) -> str:
    s = strip_media_suffixes(stem).strip()
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", s).strip(" .")
    if not s:
        s = "converted_track"
    if len(s) > 110:
        s = s[:110].rstrip(" .")
    return s


def choose_output_path(src: Path, out_dir: Path, stem: str, ext: str, overwrite: bool,
                       reserved: set[str] | None = None) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    base = clean_output_stem(stem)
    if ext and not ext.startswith("."):
        ext = "." + ext
    candidate = out_dir / (base + ext)
    i = 1
    while True:
        key = str(candidate).lower()
        is_source = str(candidate.resolve()).lower() == str(src.resolve()).lower()
        reserved_conflict = reserved is not None and key in reserved
        exists_conflict = candidate.exists() and not overwrite
        if not is_source and not reserved_conflict and not exists_conflict:
            return candidate
        candidate = out_dir / f"{base} ({i}){ext}"
        i += 1


def convert_file(source: str | Path, output_dir: str | Path | None = None, options: ConverterOptions | None = None,
                 progress: Callable | None = None) -> ConversionReport:
    """转换单个文件。progress(当前值, 总量, 文本) 可跨线程调用。"""
    opts = options or ConverterOptions()
    src = Path(source).expanduser().resolve()
    rep = ConversionReport(source=str(src))
    t0 = time.perf_counter()
    logs: list[str] = []

    def note(msg: str) -> None:
        logs.append(msg)

    def emit(cur: int, total: int, text: str) -> None:
        if progress:
            try:
                progress(cur, total, text)
            except Exception:
                pass

    tmp_path: Path | None = None
    transcode_tmp: Path | None = None
    target = OUTPUT_FORMAT_BY_KEY["original"]
    try:
        if IMPORT_ERROR:
            raise ConverterError("运行所需的解码/标签模块未成功加载。请确认整个文件夹完整，并通过根目录的启动脚本运行。\n" + IMPORT_ERROR)
        if not src.is_file():
            raise ConverterError(f"找不到输入文件：{src}")
        target_key = (opts.output_format or "original").strip()
        if target_key not in OUTPUT_FORMAT_BY_KEY:
            raise ConverterError(f"不支持的输出格式：{target_key}")
        target = OUTPUT_FORMAT_BY_KEY[target_key]
        will_transcode = target.key != "original"
        rep.target_format = target.key
        rep.target_label = target.label
        if will_transcode and not FFMPEG_EXE.is_file():
            raise ConverterError("找不到内置 FFmpeg 转码引擎。请确认 app/vendor/ffmpeg/ffmpeg.exe 完整，或重新解压完整程序文件夹。")
        kind = detect_kind(src)
        rep.input_kind = KIND_LABELS.get(kind, kind)
        rep.source_size = src.stat().st_size
        out_dir = Path(output_dir or DEFAULT_OUTPUT_DIR).expanduser().resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
        note(f"输入：{src.name}（{human_size(rep.source_size)}），识别为 {rep.input_kind}；输出目标：{target.label}")
        emit(0, 1, "正在分析文件…")

        # 使用同目录临时文件保证最终原子替换
        fd, tmp_name = tempfile.mkstemp(prefix=".musictmp_", suffix=".part", dir=str(out_dir))
        os.close(fd)
        tmp_path = Path(tmp_name)

        tags: dict = {}
        cover: bytes | None = None
        ncm_meta: dict = {}
        qq_mid = ""
        original_source = ""
        audio_sha = ""

        if kind == "qq":
            meta_tail = qm_musicex.parse_file_tail(src)
            qq_mid = (meta_tail or {}).get("song_mid", "") or ""
            if meta_tail and meta_tail.get("format") == "musicex":
                ekey = _resolve_ekey(meta_tail, opts, rep.warnings, source=src)
                note("已取得 ekey，采用流式解密" + ("（随后转码）" if will_transcode else "（不解码/不重编码）") + "。")
                parsed_audio_size = int(meta_tail.get("audio_size", 0) or 0)
                audio_size = _musicex_real_audio_size(src, ekey, parsed_audio_size)
                if audio_size != parsed_audio_size:
                    note("已校正 MusicEx 音频区边界，保留完整末帧。")
                emit(0, audio_size or 1, "准备解密音频…")
                container, audio_sha = _stream_decrypt_qmc(src, tmp_path, ekey, audio_size,
                                                           emit)
                rep.audio_size = audio_size
                original_source = "QQMusic MusicEx"
            else:
                # legacy QTag/STag 或普通 QMCv1/v2
                ref = _reference_decode(src, "qq", opts_ekey=_clean_ekey(opts.ekey or os.environ.get("MUSIC_CONVERTER_EKEY")))
                tmp_path.write_bytes(ref.payload)
                container = ref.container.lower()
                tags, cover = ref.tags, ref.cover
                audio_sha = hashlib.sha256(ref.payload).hexdigest()
                rep.audio_size = len(ref.payload)
                original_source = ref.source or "QQMC 参考解码器"
                note(f"使用 {original_source} 完成解密（{human_size(rep.audio_size)}）。")
        elif kind in ("ncm", "kgm", "kwm"):
            ref = _reference_decode(src, kind)
            emit(0, max(1, len(ref.payload)), "正在解密与校验音频…")
            tmp_path.write_bytes(ref.payload)
            container = ref.container.lower() or _sniff_container(ref.payload[:64])
            tags, cover = ref.tags, ref.cover
            audio_sha = hashlib.sha256(ref.payload).hexdigest()
            rep.audio_size = len(ref.payload)
            original_source = ref.source or kind
            if kind == "ncm":
                ncm_meta = parse_ncm_meta(src)
                note(f"使用 {original_source} 完成解密（{human_size(rep.audio_size)}），" + ("随后按所选格式转码。" if will_transcode else "未重编码。"))
        else:  # plain：原样保留模式只复制补标签；否则交给 FFmpeg
            existing, existing_cover = _read_plain_existing(src)
            container = _set_plain_container(src) or _sniff_container(src.read_bytes()[:64])
            if not will_transcode and container not in DIRECT_CONTAINERS:
                raise ConverterError("“原样保留”只支持无需重新编码的普通格式（FLAC/MP3/AAC/M4A/M4B/M4R/OGG/OPUS/WAV/AIFF/WavPack/TTA 等）。\n请在“输出格式”中选择需要的目标格式，再点击开始转换。")
            audio_sha = _copy_file_with_hash(src, tmp_path, emit)
            tags, cover = existing, existing_cover
            rep.audio_size = tmp_path.stat().st_size
            original_source = "普通音频（原始复制）" if not will_transcode else "普通音频/视频输入"
            note("输入可按原样保留：原始字节直接复制并补标签，不做转码。" if not will_transcode else "输入是普通音频/视频，将按所选目标格式转码。")

        rep.container = container
        # 额外验证解密结果（FLAC 检查元数据块与帧边界）
        if container == "flac":
            off, frames = _flac_frames(tmp_path)
            if frames <= 0:
                raise ConverterError("FLAC 音频帧长度为 0，解密结果无效。")
            if kind == "qq" and rep.audio_size and tmp_path.stat().st_size != rep.audio_size:
                rep.warnings.append("解密后文件长度与原加密文件记录的音频区长度不完全一致，请试听确认。")
        elif container == "bin":
            raise ConverterError("解密完成，但无法识别输出音频格式（未得到可播放的 FLAC/MP3/OGG 等）。密钥可能不正确。")

        if will_transcode:
            note("转码目标：" + target.label + " — " + target.description)
            if target.lossless is False:
                rep.warnings.append(f"{target.label} 为有损编码，音质会低于源音频；FLAC/WAV 等无损目标也不会恢复有损源已丢失的细节。")
            fd2, tmp_name2 = tempfile.mkstemp(prefix=".musictrans_", suffix=target.extension, dir=str(out_dir))
            os.close(fd2)
            transcode_tmp = Path(tmp_name2)
            emit(0, 1, f"正在转码为 {target.label}…")
            _transcode_audio(tmp_path, transcode_tmp, target, emit)
            try:
                tmp_path.unlink()
            except OSError:
                pass
            tmp_path = transcode_tmp
            transcode_tmp = None
            container = target.container
            rep.container = container
            rep.transcoded = True
            note(f"内置 FFmpeg 已转码为 {target.label}（{human_size(tmp_path.stat().st_size)}）。")
            if container == "flac":
                off, frames = _flac_frames(tmp_path)
                if frames <= 0:
                    raise ConverterError("转码后的 FLAC 不含有效音频帧。")

        # 先留一份音频帧哈希（FLAC）
        if container == "flac":
            before_frames = flac_audio_sha256(tmp_path)
            try:
                before_md5 = FLAC(str(tmp_path)).info.md5_signature
            except Exception:
                before_md5 = 0
        else:
            before_frames = ""
            before_md5 = 0

        emit(0, 1, "正在匹配歌词、封面与曲目信息…")
        meta = enrich_media(src, kind, container, tags, cover, ncm_meta, qq_mid, opts)
        rep.title, rep.artist, rep.album = meta.title, meta.artist, meta.album
        rep.lyric_source, rep.cover_source, rep.metadata_source = meta.lyric_source, meta.cover_source, meta.metadata_source
        note(f"曲目：{meta.artist or '未知歌手'} - {meta.title or '未知标题'}" + (f"（专辑：{meta.album}）" if meta.album else ""))
        if opts.embed_lyrics:
            note("歌词：" + (f"{len(meta.lyrics)} 字符，来源：{meta.lyric_source}" if meta.lyrics else "未找到可用歌词（仍会输出音频）"))
        if opts.embed_cover:
            note("封面：" + (f"{human_size(len(meta.cover))}，来源：{meta.cover_source}" if meta.cover else "未找到封面（仍会输出音频）"))

        emit(0, 1, "正在写入音乐标签、歌词和封面…")
        fields = embed_metadata(tmp_path, container, meta, opts)
        rep.fields_embedded = fields
        rep.lyrics_embedded = "lyrics" in fields
        rep.cover_embedded = "cover" in fields

        # 验证写入标签没有动到 FLAC 音频帧
        if container == "flac":
            after_frames = flac_audio_sha256(tmp_path)
            try:
                after_md5 = FLAC(str(tmp_path)).info.md5_signature
            except Exception:
                after_md5 = 0
            rep.flac_stream_md5_before = f"{before_md5:032x}" if isinstance(before_md5, int) else str(before_md5)
            rep.flac_stream_md5_after = f"{after_md5:032x}" if isinstance(after_md5, int) else str(after_md5)
            rep.audio_frames_untouched = (after_frames == before_frames and after_md5 == before_md5)
            if not rep.audio_frames_untouched:
                raise ConverterError("内部校验未通过：写标签后 FLAC 音频帧发生了变化，已中止，未写出正式文件。")

        ext = _sniff_extension(container)
        final_path = choose_output_path(src, out_dir, src.stem, ext, opts.overwrite)
        os.replace(str(tmp_path), str(final_path))
        tmp_path = None
        rep.output = str(final_path)
        rep.output_size = final_path.stat().st_size
        rep.audio_sha256 = audio_sha
        rep.ok = True
        if opts.export_lyrics and meta.lyrics:
            try:
                lrc_path = final_path.with_suffix(".lrc")
                lrc_path.write_text(meta.lyrics, encoding="utf-8")
                note(f"另存歌词：{lrc_path.name}")
            except Exception as e:
                rep.warnings.append(f"另存歌词失败：{e}")
        note(f"输出：{final_path}（{human_size(rep.output_size)}）")
        if container == "flac" and not rep.transcoded:
            note("音频帧 SHA-256 写标签前后一致，STREAMINFO MD5 不变 → 音频数据未被重编码或改动。")
        elif rep.transcoded:
            note("已按所选目标格式重新编码；原始音频未被修改。")
        if opts.delete_source:
            try:
                if final_path.resolve() == src.resolve():
                    raise OSError("输出文件与源文件是同一路径")
                src.unlink()
                rep.source_deleted = True
                note(f"已删除源文件：{src.name}（释放 {human_size(rep.source_size)}）")
            except Exception as e:
                msg = f"输出已成功，但未能删除源文件（{type(e).__name__}: {e}）"
                rep.warnings.append(msg)
                note(msg)
        emit(1, 1, "转换完成")
    except ConverterError as e:
        rep.error = str(e)
    except PermissionError as e:
        rep.error = f"没有权限写入目标文件，可能它正被播放器占用或在受保护目录。\n{type(e).__name__}: {e}"
    except FileNotFoundError as e:
        rep.error = f"找不到文件或目录：{e}"
    except MemoryError:
        rep.error = "内存不足，请关闭大型程序后重试。"
    except KeyboardInterrupt:
        rep.error = "操作已取消。"
    except Exception as e:  # 未预料的异常仍给出可读报告
        rep.error = f"转换失败：{type(e).__name__}: {e}"
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except Exception:
                pass
        if transcode_tmp is not None:
            try:
                transcode_tmp.unlink(missing_ok=True)
            except Exception:
                pass
        rep.elapsed = time.perf_counter() - t0
        rep.log = "\n".join(logs + ([f"错误：{rep.error}"] if rep.error else []))
    return rep
