#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""MediaForge：本地音视频格式转换命令行入口。

示例：
    python converter_cli.py "夏目友人帐.mflac" -o "D:\Music\输出"
    python converter_cli.py "D:\QQMusic\VipSongsDownload" -o "D:\Music\输出" --export-lyrics
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import converter_core as core  # noqa: E402


SUPPORTED_EXTS = (
    core.QQ_V2_EXTS | core.QQ_V1_EXTS | core.KG_EXTS | {".ncm", ".kwm"} | core.PLAIN_EXTS | core.EXTRA_INPUT_EXTS
)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="mediaforge",
        description="MediaForge：解密 QQ 音乐 / 网易云 / 酷狗 / 酷我 加密音频，写入歌词、封面和标签。默认原样保留不重编码；也可转码导出其他音频格式。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "说明：\n"
            "  · 默认 --format original：解密后还原原始容器（如 .mflac → .flac），普通音频只复制并补全标签，音轨字节不变。\n"
            "  · --format flac/wav/aiff/alac/wavpack/tta 为无损目标；--format mp3/m4a_aac/aac/ogg/opus 会重新编码并有损。\n"
            "  · QQ 音乐 MusicEx 的 ekey：优先 --ekey，其次本机缓存；未缓存时尝试从已登录并运行的 QQMusic.exe 获取并缓存，取得后可离线转换该曲。\n"
            "  · 示例：python converter_cli.py \"song.mflac\" -o \"D:\\Music\\输出\" --format mp3 --no-online"
        ),
    )
    p.add_argument("inputs", nargs="*", help="音乐文件，或包含音乐文件的文件夹（可多个）")
    p.add_argument("-o", "--out", metavar="DIR", help="输出文件夹（默认：一级目录\\generated-data\\output，未选择时自动创建）")
    p.add_argument("-r", "--recursive", action="store_true", help="扫描文件夹的子文件夹")
    p.add_argument("--overwrite", action="store_true", help="覆盖同名输出")
    p.add_argument("--format", dest="format", default="original", choices=[f.key for f in core.OUTPUT_FORMATS],
                   help="输出格式：" + " / ".join(f"{f.key}={f.label}" for f in core.OUTPUT_FORMATS))
    p.add_argument("--no-lyrics", action="store_true", help="不写入歌词")
    p.add_argument("--no-cover", action="store_true", help="不读取/写入封面")
    p.add_argument("--no-tags", action="store_true", help="不写入歌曲名/歌手/专辑等标签")
    p.add_argument("--no-online", "--offline", dest="offline", action="store_true", help="不联网匹配歌词/封面（只用文件内和同目录素材）")
    p.add_argument("--no-sidecar", action="store_true", help="不读取同目录 .lrc / cover.jpg 等侧车文件")
    p.add_argument("--export-lyrics", action="store_true", help="另外把歌词保存为同名 .lrc 文件")
    p.add_argument("--delete-source", action="store_true", help="转换后删除源文件（默认保留；仅成功后删除，失败或取消不删除）")
    p.add_argument("--ekey", default=None, help="为 QQ 音乐 MusicEx 文件手动指定 base64 ekey")
    p.add_argument("--cookie", default=None, help="QQ 音乐网页 Cookie（也可用环境变量 MUSIC_CONVERTER_COOKIE）")
    p.add_argument("--uin", default=None, help="QQ 音乐 uin（也可用环境变量 MUSIC_CONVERTER_UIN）")
    p.add_argument("--json", action="store_true", dest="json_out", help="向标准输出打印 JSON 报告（不打印进度）")
    p.add_argument("--report", metavar="FILE", help="把 JSON 报告写入文件")
    p.add_argument("--quiet", action="store_true", help="安静模式")
    p.add_argument("--list-formats", action="store_true", help="列出可直接处理的扩展名后退出")
    p.add_argument("--drag-help", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--version", action="version", version="MediaForge 0.4.2")
    return p


def collect_inputs(paths: list[str], recursive: bool, quiet: bool) -> tuple[list[Path], list[str]]:
    files: list[Path] = []
    notes: list[str] = []
    seen: set[str] = set()
    for raw in paths:
        p = Path(raw).expanduser().resolve()
        if p.is_file():
            files.append(p)
        elif p.is_dir():
            it = p.rglob("*") if recursive else p.glob("*")
            found = sorted((x for x in it if x.is_file() and x.suffix.lower() in SUPPORTED_EXTS),
                           key=lambda x: x.name.lower())
            notes.append(f"文件夹 {p.name}：找到 {len(found)} 个可识别音频")
            files.extend(found)
        else:
            notes.append(f"找不到：{p}")
    result: list[Path] = []
    for f in files:
        k = str(f).lower()
        if k not in seen:
            seen.add(k)
            result.append(f)
    return result, notes


def _safe_console() -> None:
    try:
        sys.stdout.reconfigure(errors="replace")
        sys.stderr.reconfigure(errors="replace")
    except Exception:
        pass


def _disable_console_quick_edit() -> bool:
    """关闭当前命令行窗口的“快速编辑”，避免点击窗口后输出被挂起。

    cmd.exe 的快速编辑模式会在用户点击窗口时进入“选择文本”状态；此时
    所有对控制台的写入都会停住，表现为进度长时间卡在某个百分比。这里
    保留窗口原有模式，只清除 ENABLE_QUICK_EDIT_MODE 并启用扩展标志。
    """
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        get_std_handle = kernel32.GetStdHandle
        get_std_handle.argtypes = [wintypes.DWORD]
        get_std_handle.restype = wintypes.HANDLE
        get_console_mode = kernel32.GetConsoleMode
        get_console_mode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        get_console_mode.restype = wintypes.BOOL
        set_console_mode = kernel32.SetConsoleMode
        set_console_mode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        set_console_mode.restype = wintypes.BOOL
        handle = get_std_handle(-10)  # STD_INPUT_HANDLE
        mode = wintypes.DWORD()
        if not get_console_mode(handle, ctypes.byref(mode)):
            return False
        new_mode = (mode.value & ~0x0040) | 0x0080
        if new_mode == mode.value:
            return True
        return bool(set_console_mode(handle, new_mode))
    except Exception:
        return False


def _print_formats() -> None:
    print("加密输入：QQ 音乐（.mflac/.mflac0/.mgg/.mgg1/.qmcflac/.qmcogg/.qmc0/.qmc2/.qmc3 等，含旧版 .tkm 等）")
    print("         网易云 .ncm；酷狗 .kgm/.kgma/.vpr；酷我 .kwm")
    print("普通输入：" + " ".join(sorted(core.PLAIN_EXTS | core.EXTRA_INPUT_EXTS)))
    print("输出格式：" + " / ".join(f"{f.key}={f.label}" for f in core.OUTPUT_FORMATS))


def _print_drag_help() -> int:
    """无参数运行拖放脚本时显示的中文帮助（由 Python 输出，避开 cmd 的编码限制）。"""
    print("============================================================")
    print(" MediaForge · 本地音视频格式转换命令行")
    print("============================================================")
    print()
    print("请把保存音乐的文件夹放到本文件上")
    print()
    print("也可以拖入单个音乐文件，或传入额外参数使用。")
    print("转换后的文件默认保存在本程序一级目录下的 generated-data\\output 文件夹（不存在时自动创建）。")
    print()
    print("可选参数：--no-online --export-lyrics --overwrite --delete-source --json --help")
    print()
    print("支持格式：")
    _print_formats()
    print()
    return 0


def main(argv: list[str] | None = None) -> int:
    _safe_console()
    _disable_console_quick_edit()
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.drag_help:
        return _print_drag_help()

    if args.list_formats:
        _print_formats()
        return 0

    if not args.inputs:
        parser.print_help()
        return 2
    files, notes = collect_inputs(args.inputs, args.recursive, args.quiet)
    if not args.json_out and not args.quiet:
        for n in notes:
            print(n)
    if not files:
        print("没有找到可处理的音乐文件。", file=sys.stderr)
        return 2

    out_dir = Path(args.out).expanduser().resolve() if args.out else core.DEFAULT_OUTPUT_DIR
    opts = core.ConverterOptions(
        embed_lyrics=not args.no_lyrics,
        embed_cover=not args.no_cover,
        embed_tags=not args.no_tags,
        overwrite=args.overwrite,
        online_metadata=not args.offline,
        use_sidecar=not args.no_sidecar,
        ekey=args.ekey,
        cookie=args.cookie,
        uin=args.uin,
        export_lyrics=args.export_lyrics,
        delete_source=args.delete_source,
        output_format=args.format,
    )

    reports: list[dict] = []
    ok_count = 0
    started = time.time()
    for i, src in enumerate(files, 1):
        if not args.json_out and not args.quiet:
            print(f"\n[{i}/{len(files)}] {src.name}")
        state = {"last": 0.0}

        def progress(cur, total, text):
            if args.json_out or args.quiet or not sys.stderr.isatty():
                return
            now = time.monotonic()
            if now - state["last"] >= 0.2 or cur >= total:
                state["last"] = now
                sys.stderr.write("\r  " + str(text)[:78].ljust(58))
                sys.stderr.flush()

        try:
            rep = core.convert_file(src, out_dir, opts, progress=progress)
        except KeyboardInterrupt:
            print("\n已取消。", file=sys.stderr)
            return 130
        if not args.json_out and not args.quiet and sys.stderr.isatty():
            sys.stderr.write("\r" + " " * 60 + "\r")
        d = dataclasses.asdict(rep)
        reports.append(d)
        if rep.ok:
            ok_count += 1
            if not args.quiet and not args.json_out:
                print(f"  [成功] {Path(rep.output).name}  |  {core.human_size(rep.output_size)}  |  {rep.elapsed:.1f}s  |  {rep.target_label}")
                if rep.transcoded:
                    print(f"         输出：{rep.target_label}（已重新编码）")
                if rep.lyrics_embedded:
                    print(f"         歌词：{rep.lyric_source or '已嵌入'}")
                if rep.cover_embedded:
                    print(f"         封面：{rep.cover_source or '已嵌入'}")
                if rep.fields_embedded:
                    print("         标签：" + ", ".join(rep.fields_embedded))
                if rep.source_deleted:
                    print(f"         源文件：已删除（释放 {core.human_size(rep.source_size)}）")
                for w in rep.warnings:
                    print("         [提示] " + w)
        else:
            if not args.json_out:
                print(f"  [失败] {rep.error or '未知错误'}", file=sys.stderr)
            for w in rep.warnings:
                if not args.json_out and not args.quiet:
                    print("         [提示] " + w)

    summary = {"total": len(files), "ok": ok_count, "failed": len(files) - ok_count,
               "elapsed": round(time.time() - started, 1), "output_dir": str(out_dir), "output_format": args.format,
               "delete_source_requested": args.delete_source,
               "source_deleted_count": sum(1 for r in reports if r.get("source_deleted")),
               "reports": reports}
    if args.json_out:
        print(json.dumps(summary, ensure_ascii=False, indent=2, default=str))
    elif not args.quiet:
        print(f"\n完成：成功 {ok_count}，失败 {len(files) - ok_count}，共 {len(files)} 个。")
        print(f"输出文件夹：{out_dir}")
    if args.report:
        try:
            rp = Path(args.report).expanduser().resolve()
            rp.parent.mkdir(parents=True, exist_ok=True)
            rp.write_text(json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        except Exception as e:
            print("写入报告失败：" + str(e), file=sys.stderr)
    return 0 if ok_count == len(files) else 1


if __name__ == "__main__":
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    raise SystemExit(main())
