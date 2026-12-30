#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""MediaForge · 本地音视频格式转换桌面界面（Tkinter，不依赖额外 GUI 包）。"""
from __future__ import annotations

import ctypes
import json
import os
import queue
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    if os.name == "nt":
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    import tkinter as tk
    import tkinter.font as tkfont
    from tkinter import filedialog, messagebox, ttk
except Exception as exc:  # pragma: no cover
    print("无法启动图形界面（tkinter）：", exc)
    raise SystemExit(1)

APP_TITLE = "MediaForge"
APP_VERSION = "0.4.2"
CURSOR_NORMAL = "left_ptr"   # 真正的普通箭头；Tk 的 "arrow" 在 Windows 上是忙指针
CURSOR_HAND = "hand2"
TIP_FONT_SIZE = 12  # 原为 9；调大约 30%（9 × 1.3 ≈ 11.7，取整 12）
HEADER_PLATFORMS = (
    ("qqmusic", "QQ音乐"),
    ("netease", "网易云"),
    ("kugou", "酷狗"),
    ("kuwo", "酷我"),
)

BG = "#eef2f9"
CARD = "#ffffff"
BORDER = "#dce3f0"
INK = "#17203a"
MUTED = "#667085"
HINT_ON_DARK = "#d1d5db"
PRIMARY = "#3457d5"
PRIMARY_DARK = "#2745b3"
SUCCESS = "#087f5b"
DANGER = "#c92a2a"
SOFT = "#f5f7fd"
PLACEHOLDER_FG = "#98a2b3"
OUTPUT_PLACEHOLDER = r"默认保存在\generated-data\output文件夹内"
SELECT_BG = "#1d4ed8"
SELECT_FG = "#ffffff"

EXTS = None


OUTPUT_KIND_NAMES = {
    ".flac": "FLAC 无损音频",
    ".mp3": "MP3 音频",
    ".m4a": "M4A 音频",
    ".wav": "WAV 音频",
    ".aiff": "AIFF 音频",
    ".aif": "AIFF 音频",
    ".ogg": "OGG 音频",
    ".opus": "Opus 音频",
    ".lrc": "LRC 歌词",
    ".jpg": "JPEG 图片",
    ".jpeg": "JPEG 图片",
    ".png": "PNG 图片",
    ".json": "JSON 报告",
    ".txt": "文本文件",
    ".m4b": "M4B 音频", ".ape": "APE 无损音频", ".wma": "WMA 音频",
    ".aac": "AAC 音频", ".m4r": "M4R 音频", ".wv": "WavPack 无损音频",
    ".dsf": "DSF 音频", ".tta": "TTA 无损音频", ".tak": "TAK 无损音频",
    ".mpc": "Musepack 音频",
    ".mkv": "MKV 视频", ".mp4v": "MP4 视频", ".mov": "MOV 视频", ".avi": "AVI 视频",
    ".webm": "WebM 视频", ".flv": "FLV 视频", ".wmv": "WMV 视频",
}


def open_in_file_explorer(path: Path, *, select_file: bool = False) -> tuple[bool, str]:
    """把打开文件夹的请求交给由启动器托管的 Windows PowerShell 后台服务。

    在部分权限上下文中，由 Python 启动的子进程无法正常调用桌面 Shell。
    因此由「启动转换器.bat」直接启动独立的后台服务，本函数只写一条请求后
    立即返回。select_file=True 时打开歌曲所在文件夹。
    """
    try:
        target = Path(path).expanduser().resolve(strict=False)
    except OSError:
        target = Path(path).expanduser()
    if not target.exists():
        return False, "路径不存在，可能已被移动或删除，请按 F5 刷新列表。"
    if select_file and not target.is_file():
        return False, "歌曲文件已不存在，可能已被移动或删除，请按 F5 刷新列表。"
    if os.name != "nt":
        return False, "仅支持使用 Windows 文件资源管理器打开。"
    folder = target.parent if select_file else target
    data_dir = core.GENERATED_APP_DATA_DIR
    ready_file = data_dir / "open-broker.ready"
    queue_dir = data_dir / "open-requests"
    if not ready_file.is_file():
        return False, "打开文件夹的后台服务尚未就绪，请完全退出程序后用「启动转换器.bat」重新启动。"
    try:
        queue_dir.mkdir(parents=True, exist_ok=True)
        request = {"path": str(folder), "time": time.time_ns()}
        temp = queue_dir / f"open-{os.getpid()}-{time.time_ns()}.tmp"
        final = temp.with_suffix(".json")
        temp.write_text(json.dumps(request, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, final)
    except OSError as exc:
        return False, f"无法把打开文件夹的请求交给后台服务：{exc}"
    return True, ""


def stop_open_in_explorer_broker() -> None:
    """通知启动器创建的 Explorer 后台服务退出；失败不影响界面关闭。"""
    try:
        data_dir = core.GENERATED_APP_DATA_DIR
        if data_dir.is_dir():
            (data_dir / "open-broker.stop").write_text(str(os.getpid()), encoding="ascii")
    except OSError:
        pass


class OutputFolderWindow:
    """程序内置的输出文件夹视图。

    内置列表不依赖外部进程，始终直接读取 App.output_dir。只有用户主动点击
    「打开路径」或右键歌曲「打开歌曲位置」时，才通过 Windows 桌面 Shell 调起
    资源管理器；若当前会话受限，则在程序内提示原因。
    """

    def __init__(self, app, path: Path):
        self.app = app
        self.path = Path(path)
        self._hint_after = None
        self.win = tk.Toplevel(app.root)
        self.win.title(f"输出文件夹 - {APP_TITLE} {APP_VERSION}")
        self.win.configure(bg=BG)
        self.win.minsize(780, 480)
        self.win.transient(app.root)
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        self.win.bind("<Escape>", lambda _e: self.close())
        self.win.bind("<F5>", lambda _e: self.refresh())
        # 先隐藏，等子控件布局完成、父窗口坐标可靠后一次性放到父窗口正中，
        # 避免首次映射时停在屏幕左上角、关闭重开后才居中的问题。
        self.win.withdraw()
        self._geometry(940, 620)
        self._build()
        self.refresh()
        self._show_centered()

    def _geometry(self, width: int, height: int):
        parent = self.app.root
        sw, sh = self.win.winfo_screenwidth(), self.win.winfo_screenheight()
        width, height = min(width, max(780, sw - 60)), min(height, max(480, sh - 80))
        try:
            parent.update_idletasks()
        except tk.TclError:
            pass
        try:
            px, py = parent.winfo_rootx(), parent.winfo_rooty()
            pw, ph = parent.winfo_width(), parent.winfo_height()
        except tk.TclError:
            px, py, pw, ph = 0, 0, sw, sh
        if pw <= 1 or ph <= 1:
            px, py, pw, ph = 0, 0, sw, sh
        x = max(0, min(sw - width, px + (pw - width) // 2))
        y = max(0, min(sh - height, py + (ph - height) // 2))
        self.win.geometry(f"{width}x{height}+{x}+{y}")
        self._placed_xy = (x, y)

    def _show_centered(self):
        """首次显示前后都以父窗口为基准居中，保持窗口尺寸不变。"""
        try:
            self._geometry(940, 620)
            self.win.deiconify()
            self.win.lift()
            self.win.focus_set()
            self.win.after_idle(lambda: self._recenter_if_open(940, 620))
            self.win.after(60, lambda: self._recenter_if_open(940, 620))
        except tk.TclError:
            pass

    def _recenter_if_open(self, width: int, height: int):
        try:
            if self.win.winfo_exists() and self.win.state() != "withdrawn":
                self.win.update_idletasks()
                parent = self.app.root
                # Tk 的 +x+y 是含边框的外轮廓原点，winfo_rootx 是客户区原点。
                # 先按预估位置显示，再量出真实边框偏移并修正，让两侧客户区中心重合。
                dx = round((self.win.winfo_rootx() + self.win.winfo_width() / 2)
                           - (parent.winfo_rootx() + parent.winfo_width() / 2))
                dy = round((self.win.winfo_rooty() + self.win.winfo_height() / 2)
                           - (parent.winfo_rooty() + parent.winfo_height() / 2))
                x, y = getattr(self, "_placed_xy", (self.win.winfo_x(), self.win.winfo_y()))
                if abs(dx) > 0 or abs(dy) > 0:
                    sw, sh = self.win.winfo_screenwidth(), self.win.winfo_screenheight()
                    x = max(0, min(sw - width, x - dx))
                    y = max(0, min(sh - height, y - dy))
                    self._placed_xy = (x, y)
                    self.win.geometry(f"{width}x{height}+{x}+{y}")
        except tk.TclError:
            pass

    def _build(self):
        ff = self.app.ff
        header = tk.Frame(self.win, bg="#1b2c68", height=82)
        header.pack(fill="x")
        header.pack_propagate(False)
        hleft = tk.Frame(header, bg="#1b2c68")
        hleft.pack(side="left", padx=24, pady=12)
        tk.Label(hleft, text="输出文件夹", bg="#1b2c68", fg="#ffffff",
                 font=(ff, 17, "bold")).pack(anchor="w")
        tk.Label(hleft, text="查看转换成功的歌曲 · 右键歌曲可打开所在位置", bg="#1b2c68", fg=HINT_ON_DARK,
                 font=(ff, 9)).pack(anchor="w", pady=(2, 0))
        tk.Label(header, text="仅显示当前保存位置", bg="#1b2c68", fg=HINT_ON_DARK,
                 font=(ff, 9)).pack(side="right", padx=24)

        body = tk.Frame(self.win, bg=BG)

        path_card = tk.Frame(body, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        path_card.pack(fill="x")
        prow = tk.Frame(path_card, bg=CARD)
        prow.pack(fill="x", padx=16, pady=(11, 3))
        tk.Label(prow, text="当前位置", bg=CARD, fg=MUTED, font=(ff, 9)).pack(side="right", padx=(10, 0))
        self.open_btn = ttk.Button(prow, text="打开路径", command=self.open_path, style="Secondary.TButton")
        self.open_btn.pack(side="right")
        self.path_label = tk.Label(path_card, text=str(self.path), bg=CARD, fg=INK,
                                   font=(ff, 11, "bold"), justify="left", anchor="w", wraplength=850)
        self.path_label.pack(fill="x", padx=16, pady=(0, 3))
        tk.Label(path_card, text="★ 默认保存在 generated-data\\output（可删除数据）；手动选择文件夹后，这里显示所选位置。",
                 bg=CARD, fg=MUTED, font=(ff, 9), anchor="w").pack(fill="x", padx=16, pady=(0, 10))

        summary_row = tk.Frame(body, bg=BG)
        summary_row.pack(fill="x", pady=(12, 6))
        self.summary_var = tk.StringVar(value="")
        tk.Label(summary_row, textvariable=self.summary_var, bg=BG, fg=INK,
                 font=(ff, 10, "bold")).pack(side="left")
        tk.Label(summary_row, text="右键歌曲打开位置 · F5 刷新 · Esc 关闭", bg=BG, fg=MUTED,
                 font=(ff, 9)).pack(side="right")

        table_card = tk.Frame(body, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        table_card.pack(fill="both", expand=True)
        wrap = tk.Frame(table_card, bg=CARD)
        wrap.pack(fill="both", expand=True, padx=12, pady=10)
        self.tree = ttk.Treeview(wrap, columns=("name", "type", "size", "modified"), show="headings",
                                 style="Files.Treeview", selectmode="browse")
        for col, text, width, anchor in (("name", "名称", 400, "w"), ("type", "类型", 150, "w"),
                                         ("size", "大小", 120, "e"), ("modified", "最后修改", 160, "center")):
            self.tree.heading(col, text=text, anchor=anchor)
            self.tree.column(col, width=width, minwidth=80, stretch=(col == "name"), anchor=anchor)
        vsb = ttk.Scrollbar(wrap, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        self.tree.tag_configure("folder", foreground=PRIMARY)
        self.tree.tag_configure("error", foreground=DANGER)
        self.context_menu = tk.Menu(self.win, tearoff=0, bg=CARD, fg=INK,
                                    activebackground=PRIMARY, activeforeground="#ffffff", font=(ff, 10))
        self.context_menu.add_command(label="打开歌曲位置", command=self.open_selected_song_location)
        self.tree.bind("<Button-3>", self._show_song_menu)
        self.empty_frame = tk.Frame(wrap, bg=CARD)
        self.empty_title = tk.Label(self.empty_frame, text="", bg=CARD, fg=INK, font=(ff, 12, "bold"))
        self.empty_title.pack()
        self.empty_text = tk.Label(self.empty_frame, text="", bg=CARD, fg=MUTED, font=(ff, 9), justify="center")
        self.empty_text.pack(pady=(6, 0))

        # 先给底部按钮栏预留位置，再放入可伸缩的列表区，避免窗口较矮时按钮被裁掉。
        footer = self.footer = tk.Frame(self.win, bg=BG)
        footer.pack(side="bottom", fill="x", padx=22, pady=(0, 14))
        self.footer_hint = tk.Label(footer, text="这里显示的是本次会话当前选择的输出位置。", bg=BG, fg=MUTED,
                                    font=(ff, 9), anchor="w")
        self.footer_hint.pack(side="left", fill="x", expand=True)
        b_close = ttk.Button(footer, text="关闭", command=self.close, style="Primary.TButton")
        b_close.pack(side="right")
        b_refresh = ttk.Button(footer, text="刷新", command=self.refresh, style="Secondary.TButton")
        b_refresh.pack(side="right", padx=(0, 8))
        body.pack(fill="both", expand=True, padx=22, pady=16)

    @staticmethod
    def _kind(path: Path) -> str:
        if path.is_dir():
            return "文件夹"
        suffix = path.suffix.lower()
        if suffix in OUTPUT_KIND_NAMES:
            return OUTPUT_KIND_NAMES[suffix]
        return (suffix[1:].upper() + " 文件") if suffix else "文件"

    def refresh(self):
        self.path_label.configure(text=str(self.path))
        try:
            self.tree.delete(*self.tree.get_children())
        except tk.TclError:
            return
        files = total = 0
        read_error = None
        try:
            all_entries = sorted(self.path.iterdir(), key=lambda p: p.name.lower())
        except FileNotFoundError:
            all_entries = []
        except OSError as exc:
            all_entries = []
            read_error = str(exc)
        # 只展示成功写出的音频文件。校验报告、歌词、封面和内部临时文件等
        # 附件仍可留在磁盘上供需要时使用，但不混进这个“输出文件夹”的歌单。
        entries = []
        for entry in all_entries:
            try:
                if entry.is_file() and entry.suffix.lower() in core.PLAIN_EXTS:
                    entries.append(entry)
            except OSError as exc:
                read_error = read_error or str(exc)
        for entry in entries:
            try:
                st = entry.stat()
                kind = self._kind(entry)
                size = core.human_size(st.st_size)
                files += 1
                total += st.st_size
                modified = time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime))
                self.tree.insert("", "end", iid=str(entry), values=(entry.name, kind, size, modified),
                                 tags=())
            except OSError as exc:
                self.tree.insert("", "end", values=(entry.name, "无法读取", "—", str(exc)),
                                 tags=("error",))
        if read_error:
            self.summary_var.set("无法读取此文件夹")
            self.empty_title.configure(text="无法读取这个文件夹")
            self.empty_text.configure(text=read_error)
            self.empty_frame.place(relx=0.5, rely=0.5, anchor="center")
            self.empty_frame.lift()
        elif files == 0:
            missing = not self.path.exists()
            self.summary_var.set("还没有音乐" if not missing else "文件夹尚未创建")
            self.empty_title.configure(text="输出文件夹还没有创建" if missing else "还没有转换成功的音乐")
            self.empty_text.configure(text="转换完成后，歌曲文件会出现在这里。" if missing else
                                      "这里只显示转换成功的音乐文件。点击主窗口的「开始转换」开始。")
            self.empty_frame.place(relx=0.5, rely=0.5, anchor="center")
            self.empty_frame.lift()
        else:
            self.empty_frame.place_forget()
            bits = [f"共 {files} 首音乐"]
            if total:
                bits.append("合计 " + core.human_size(total))
            self.summary_var.set("  ·  ".join(bits))

    def _flash_footer(self, text: str, milliseconds: int = 3500):
        """临时在底部显示操作反馈，不改变按钮文案或抢占输入焦点。"""
        try:
            self.footer_hint.configure(text=text)
            if self._hint_after is not None:
                try:
                    self.win.after_cancel(self._hint_after)
                except tk.TclError:
                    pass
            self._hint_after = self.win.after(milliseconds, self._reset_footer_hint)
        except tk.TclError:
            pass

    def _reset_footer_hint(self):
        self._hint_after = None
        try:
            self.footer_hint.configure(text="这里显示的是本次会话当前选择的输出位置。")
        except tk.TclError:
            pass

    def open_path(self):
        """按钮「打开路径」：在资源管理器中打开当前显示的输出文件夹。"""
        ok, detail = open_in_file_explorer(self.path)
        if ok:
            self._flash_footer("已请求系统打开当前路径，资源管理器窗口可能稍后出现。")
            return
        messagebox.showwarning(APP_TITLE, f"无法在文件资源管理器中打开：\n{self.path}\n\n{detail}",
                               parent=self.win)

    def _show_song_menu(self, event):
        """右键歌曲：只选中被点击的歌曲并弹出「打开歌曲位置」。"""
        row = self.tree.identify_row(event.y)
        if not row:
            return "break"
        self.tree.selection_set(row)
        self.tree.focus(row)
        try:
            self.context_menu.tk_popup(event.x_root, event.y_root)
        finally:
            try:
                self.context_menu.grab_release()
            except tk.TclError:
                pass
        return "break"

    def open_selected_song_location(self):
        """右键菜单：在资源管理器中打开歌曲所在文件夹。"""
        selected = self.tree.selection()
        if not selected:
            return
        song = Path(selected[0])
        ok, detail = open_in_file_explorer(song, select_file=True)
        if ok:
            self._flash_footer(f"已请求打开歌曲所在位置：{song.name}", 4500)
            return
        messagebox.showwarning(APP_TITLE, f"无法在文件资源管理器中打开歌曲所在位置：\n{song}\n\n{detail}",
                               parent=self.win)

    def close(self):
        if self._hint_after is not None:
            try:
                self.win.after_cancel(self._hint_after)
            except tk.TclError:
                pass
            self._hint_after = None
        try:
            self.context_menu.unpost()
        except (AttributeError, tk.TclError):
            pass
        try:
            self.win.destroy()
        except tk.TclError:
            pass
        if getattr(self.app, "_output_window", None) is self:
            self.app._output_window = None


class HoverTip:
    """悬停在控件或文字上时显示透明底说明，移开后自动收起。"""

    def __init__(self, widgets, text: str, *, font, delay: int = 260, wraplength: int = 0,
                 anchor_widget=None, area_widget=None, on_show=None, on_hide=None):
        self.widgets = tuple(widgets)
        self.text = text
        self.font = font
        self.delay = delay
        self.wraplength = wraplength
        self.anchor_widget = anchor_widget or self.widgets[0]
        self.area_widget = area_widget or self.anchor_widget
        self.on_show = on_show
        self.on_hide = on_hide
        self._host = self.widgets[0]
        self._after_id = None
        self._hide_id = None
        self.tip_window: tk.Toplevel | None = None
        for widget in self.widgets:
            widget.bind("<Enter>", self._enter, add="+")
            widget.bind("<Leave>", self._leave, add="+")
            widget.bind("<Destroy>", self._on_destroy, add="+")

    def _enter(self, _event=None):
        if self._hide_id is not None:
            try:
                self._host.after_cancel(self._hide_id)
            except tk.TclError:
                pass
            self._hide_id = None
        if self.tip_window is not None or self._after_id is not None:
            return
        self._after_id = self._host.after(self.delay, self._show)

    def _leave(self, _event=None):
        if self._after_id is not None:
            try:
                self._host.after_cancel(self._after_id)
            except tk.TclError:
                pass
            self._after_id = None
        if self.tip_window is not None and self._hide_id is None:
            self._hide_id = self._host.after(120, self._hide_if_outside)

    def _hide_if_outside(self):
        self._hide_id = None
        try:
            pointer_widget = self._host.winfo_containing(self._host.winfo_pointerx(),
                                                           self._host.winfo_pointery())
        except Exception:
            pointer_widget = None
        if pointer_widget not in self.widgets:
            self.hide()

    def _on_destroy(self, _event=None):
        self.hide()

    def _show(self):
        self._after_id = None
        if self.tip_window is not None:
            return
        host = self._host
        tip = None
        try:
            tip = tk.Toplevel(host)
            tip.withdraw()
            tip.overrideredirect(True)
            # 透明底提示：将窗口底色设为透明色键，只留下独立的提示文字。
            # 底色采用卡片同色，文字边缘的抗锯齿可自然融入白色卡片。
            transparent_key = CARD
            tip.configure(bg=transparent_key)
            tk.Label(tip, text=self.text, bg=transparent_key, fg=MUTED, font=self.font,
                     justify="center", anchor="center", wraplength=self.wraplength,
                     padx=4, pady=2, highlightthickness=0, bd=0).pack()
            try:
                tip.attributes("-transparentcolor", transparent_key)
            except tk.TclError:
                pass
            tip.update_idletasks()
            width, height = tip.winfo_width(), tip.winfo_height()
            anchor = self.anchor_widget
            area = self.area_widget
            # 说明文字只显示在复选框标签下方的留白里：以选项卡片的内部宽度
            # 水平居中，并在标签底边与卡片底边之间的空白带内垂直居中。
            # 不再向下额外偏移一行，避免提示贴到底边或靠近控件标签。
            area_x, area_y = area.winfo_rootx(), area.winfo_rooty()
            area_w, area_h = area.winfo_width(), area.winfo_height()
            x = area_x + (area_w - width) // 2
            zone_top = anchor.winfo_rooty() + anchor.winfo_height() + 4
            zone_bottom = area_y + area_h - 5
            y = zone_top + max(0, (zone_bottom - zone_top - height) // 2)
            sw, sh = host.winfo_screenwidth(), host.winfo_screenheight()
            x = max(4, min(x, sw - width - 8))
            if y + height > sh - 8:
                y = max(4, anchor.winfo_rooty() - height - 4)
            tip.geometry(f"+{x}+{y}")
            self.tip_window = tip
            if callable(self.on_show):
                self.on_show()
            tip.deiconify()
        except tk.TclError:
            if tip is not None:
                try:
                    tip.destroy()
                except tk.TclError:
                    pass
            self.tip_window = None
            if callable(self.on_hide):
                try:
                    self.on_hide()
                except tk.TclError:
                    pass

    def hide(self):
        for attr in ("_after_id", "_hide_id"):
            aid = getattr(self, attr)
            if aid is not None:
                try:
                    self._host.after_cancel(aid)
                except tk.TclError:
                    pass
                setattr(self, attr, None)
        if self.tip_window is not None:
            try:
                self.tip_window.destroy()
            except tk.TclError:
                pass
            self.tip_window = None
            if callable(self.on_hide):
                try:
                    self.on_hide()
                except tk.TclError:
                    pass


class ClickHint:
    """点击区域空白处时，在鼠标附近显示的轻量透明灰字说明。"""

    def __init__(self, master, font):
        self.master = master
        self.font = font
        self.window: tk.Toplevel | None = None
        self.label: tk.Label | None = None
        self._hide_id = None

    def show(self, event, text: str, *, surface: str = CARD, wraplength: int = 620):
        self.hide()
        tip = None
        try:
            tip = tk.Toplevel(self.master)
            tip.withdraw()
            tip.overrideredirect(True)
            tip.configure(bg=surface)
            self.label = tk.Label(tip, text=text, bg=surface, fg=MUTED, font=self.font,
                                  justify="left", anchor="w", wraplength=wraplength,
                                  padx=2, pady=1, highlightthickness=0, bd=0)
            self.label.pack()
            try:
                tip.attributes("-transparentcolor", surface)
            except tk.TclError:
                pass
            tip.update_idletasks()
            width, height = tip.winfo_width(), tip.winfo_height()
            sw, sh = tip.winfo_screenwidth(), tip.winfo_screenheight()
            x = event.x_root + 14
            y = event.y_root + 16
            if x + width > sw - 8:
                x = event.x_root - width - 12
            if y + height > sh - 8:
                y = event.y_root - height - 12
            tip.geometry(f"+{max(4, x)}+{max(4, y)}")
            self.window = tip
            tip.deiconify()
            tip.lift()
            self._hide_id = tip.after(6500, self.hide)
        except tk.TclError:
            if tip is not None:
                try:
                    tip.destroy()
                except tk.TclError:
                    pass
            self.window = None

    def hide(self):
        win, self.window = self.window, None
        self.label = None
        if win is not None:
            try:
                win.destroy()
            except tk.TclError:
                pass


# 提示只放说明正文（不再额外显示标题）。
CHECK_TIPS = {
    "embed_lyrics": "从同目录.lrc、文件内原有歌词或联网匹配取得歌词，写入标签；不改动音频。",
    "embed_cover": "从同目录图片、文件原有封面或联网匹配取得封面并嵌入；不改动音频。",
    "write_tags": "写入标题、歌手、专辑、年份、曲目号、碟号和流派等标签；不改动音频。",
    "online_metadata": "联网匹配歌曲信息、歌词和封面，只发送检索词，不上传音频；取消后仅用本地数据。",
    "sidecar": "无需联网，优先读取同目录的.lrc歌词及同名图片、cover.jpg、folder.jpg等封面。",
    "overwrite": "输出文件夹已有同名文件时直接替换；不勾选时自动加(1)、(2)…保留旧文件。",
    "export_lyrics": "在输出文件旁另存一份同名.lrc纯文本歌词，方便车载设备或其他播放器使用。",
    "delete_source": "仅当输出成功并校验通过后才删除源音频；失败、取消或被占用时保留。不可恢复，不删歌词和封面。",
}

SECTION_TIPS = {
    "files": "点击右上方「添加歌曲」可一次选择多个文件；「添加文件夹」会自动扫描子文件夹。双击列表中的歌曲可查看转换详情和失败原因。",
    "options": "在这里选择输出位置和需要写入的歌词、封面、标签。将鼠标移到任一复选框或文字上，可查看该选项的详细说明。",
    "log": "这里显示转换进度、成功结果和失败原因。列表中的文件可直接双击，查看输出路径或失败详情。",
}


class CheckMark(tk.Frame):
    """像素风方形复选框：未选中为空白，选中时框内显示一个黑色小方块。"""

    BOX_SIZE = 15
    DOT_SIZE = 7

    def __init__(self, master, text: str, variable: tk.BooleanVar, font, bg: str = CARD,
                 tip_text: str = "", tip_font=None, tip_wraplength: int = 0,
                 tip_anchor=None, tip_area=None, tip_on_show=None, tip_on_hide=None,
                 on_click=None):
        super().__init__(master, bg=bg, cursor="hand2", takefocus=1, highlightthickness=0)
        self.variable = variable
        self._enabled = True
        self._on_click = on_click
        self._bg = bg
        self.box = tk.Canvas(self, width=self.BOX_SIZE, height=self.BOX_SIZE, bg=bg,
                             bd=0, highlightthickness=0, cursor="hand2", takefocus=0)
        self.box.pack(side="left", padx=(0, 4))
        self.label = tk.Label(self, text=text, bg=bg, fg=INK, font=font, cursor="hand2", takefocus=0)
        self.label.pack(side="left")
        for w in (self.box, self.label, self):
            w.bind("<Button-1>", self._click)
        self.bind("<space>", self._click)
        self._var_trace = variable.trace_add("write", self._on_variable_change)
        self.tooltip = (HoverTip((self.box, self.label), tip_text, font=tip_font or font,
                                 wraplength=tip_wraplength, anchor_widget=tip_anchor,
                                 area_widget=tip_area,
                                 on_show=tip_on_show, on_hide=tip_on_hide) if tip_text else None)
        self._draw()

    def _on_variable_change(self, *_args):
        try:
            self._draw()
        except tk.TclError:
            pass

    def _draw(self):
        """自绘成清晰的像素块：白底细灰边框，选中时只加一个居中的黑色小方块。"""
        c = self.box
        c.delete("all")
        size = self.BOX_SIZE
        border = "#9aa1ae" if self._enabled else "#cbd5e1"
        interior = CARD if self._enabled else "#f8fafc"
        c.create_rectangle(0, 0, size - 1, size - 1, fill=border, outline="")
        c.create_rectangle(1, 1, size - 2, size - 2, fill=interior, outline="")
        if bool(self.variable.get()):
            dot = self.DOT_SIZE
            x0 = (size - dot) // 2
            y0 = (size - dot) // 2
            c.create_rectangle(x0, y0, x0 + dot - 1, y0 + dot - 1,
                               fill="#111111" if self._enabled else "#b8c0cf", outline="")

    def _click(self, _event=None):
        if not self._enabled:
            return "break"
        if callable(self._on_click):
            self._on_click()
        self.focus_set()
        self.variable.set(not self.variable.get())
        return "break"

    def set_enabled(self, enabled: bool):
        self._enabled = enabled
        cursor = CURSOR_HAND if enabled else CURSOR_NORMAL
        self.configure(cursor=cursor)
        self.box.configure(cursor=cursor)
        self.label.configure(cursor=cursor, fg=INK if enabled else "#94a3b8")
        self._draw()


def _import_core():
    global EXTS
    import converter_core as core
    EXTS = core.QQ_V2_EXTS | core.QQ_V1_EXTS | core.KG_EXTS | {".ncm", ".kwm"} | core.PLAIN_EXTS | core.EXTRA_INPUT_EXTS
    return core


try:
    core = _import_core()
except Exception as _e:  # 极小概率：连模块文件都缺失
    try:
        r = tk.Tk()
        r.withdraw()
        messagebox.showerror(APP_TITLE, f"无法加载转换核心：{_e}\n请确认程序文件完整。")
        r.destroy()
    except Exception:
        pass
    raise SystemExit(1)


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.items: dict[str, dict] = {}
        self._iid = 0
        self.queue: queue.Queue = queue.Queue()
        self.worker: threading.Thread | None = None
        self.running = False
        self.cancel_event = threading.Event()
        self.results: list = []
        self.output_dir: Path = core.DEFAULT_OUTPUT_DIR
        self._output_window = None
        self._active_region: str | None = None
        self.settings_path = core.APP_DATA / "gui-settings.json"
        self._load_settings()
        try:
            # 没手动选择输出文件夹时使用 generated-data\output；不存在就自动新建。
            core.DEFAULT_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass

        root.title(f"{APP_TITLE} {APP_VERSION}")
        root.configure(bg=BG)
        # 默认窗高给底部「转换记录」留足空间，启动即可完整读到三条欢迎提示。
        root.geometry("1080x975")
        root.minsize(960, 780)
        self._center_window(1080, 975)
        self.ff = self._pick_font()
        self.tip_ff = self._pick_tip_font()
        self._header_ui_font = tkfont.Font(root=root, font=(self.ff, 9))
        self._make_icon()
        self._style()
        self._build()
        self._draw_header()
        self._refresh_count()
        self._bind_shortcuts()
        self._bind_click_hints()
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        root.after(80, self._poll_queue)

    # ------------------------------------------------------------------ 基础
    def _pick_font(self) -> str:
        fams = set(tkfont.families(self.root))
        for name in ("Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI"):
            if name in fams:
                return name
        return "TkDefaultFont"

    def _pick_tip_font(self) -> str:
        """提示卡使用与选项文字不同的字体，便于一眼区分说明与控件。"""
        fams = set(tkfont.families(self.root))
        for name in ("Noto Sans SC", "DengXian", "SimHei", "KaiTi", "Segoe UI"):
            if name in fams and name != self.ff:
                return name
        return "TkDefaultFont"

    def _tip_shown(self):
        # 提示卡占用脚注所在的区域，短暂隐藏脚注文字而保留占位，避免布局跳动，
        # 同时保证提示卡不盖住任何一个复选框标签。
        if hasattr(self, "option_hint"):
            self.option_hint.configure(fg=CARD)

    def _tip_hidden(self):
        if hasattr(self, "option_hint"):
            self.option_hint.configure(fg=MUTED)

    def _center_window(self, w: int, h: int):
        self.root.update_idletasks()
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        x = max(0, (sw - w) // 2)
        y = max(0, (sh - h) // 2 - 20)
        self.root.geometry(f"{w}x{h}+{x}+{y}")

    def _make_icon(self):
        ico = ROOT / "assets" / "app.ico"
        if ico.exists():
            try:
                self.root.iconbitmap(default=str(ico))
            except Exception:
                pass

    def _load_settings(self):
        try:
            j = json.loads(self.settings_path.read_text(encoding="utf-8"))
            s = j.get("output_dir")
            if s:
                p = Path(s).expanduser()
                if not p.is_absolute():
                    p = core.TOP_DIR / p
                legacy_defaults = {
                    Path.home() / "Music" / "已转换", ROOT / "已转换",
                    core.TOP_DIR / "已转换", ROOT / "output",
                    core.TOP_DIR / "output", core.DEFAULT_OUTPUT_DIR,
                }
                try:
                    is_legacy = p.resolve() in {x.resolve() for x in legacy_defaults}
                except Exception:
                    is_legacy = False
                if not is_legacy:
                    self.output_dir = p
        except Exception:
            pass

    def _save_settings(self):
        try:
            self.settings_path.parent.mkdir(parents=True, exist_ok=True)
            # 默认输出目录不写死当前盘符：留空即可，搬移/解压到别处后仍自动用新的默认位置。
            # 只有用户手动选过其它目录才保存绝对路径。
            saved = "" if self._is_default_output_dir() else str(self.output_dir)
            self.settings_path.write_text(json.dumps({"output_dir": saved}, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass

    def _style(self):
        s = ttk.Style(self.root)
        try:
            s.theme_use("clam")
        except Exception:
            pass
        ff = self.ff
        s.configure("TFrame", background=BG)
        s.configure("Card.TFrame", background=CARD)
        s.configure("Card.TLabel", background=CARD, foreground=INK, font=(ff, 9))
        s.configure("CardMuted.TLabel", background=CARD, foreground=MUTED, font=(ff, 9))
        s.configure("Section.TLabel", background=CARD, foreground=INK, font=(ff, 11, "bold"))
        s.configure("Step.TLabel", background=CARD, foreground=PRIMARY, font=("Segoe UI", 11, "bold"))
        s.configure("Primary.TButton", background=PRIMARY, foreground="#ffffff", bordercolor=PRIMARY,
                    lightcolor=PRIMARY, darkcolor=PRIMARY, focusthickness=0, padding=(20, 10), font=(ff, 10, "bold"))
        s.map("Primary.TButton",
              background=[("disabled", "#b7c3e4"), ("active", PRIMARY_DARK), ("pressed", PRIMARY_DARK)],
              foreground=[("disabled", "#f4f6fc")],
              bordercolor=[("disabled", "#b7c3e4"), ("active", PRIMARY_DARK)],
              lightcolor=[("disabled", "#b7c3e4"), ("active", PRIMARY_DARK)],
              darkcolor=[("disabled", "#b7c3e4"), ("active", PRIMARY_DARK)])
        s.configure("Secondary.TButton", background="#ffffff", foreground=PRIMARY, bordercolor="#c7d2ee",
                    lightcolor="#ffffff", darkcolor="#ffffff", focusthickness=0, padding=(12, 6), font=(ff, 9))
        s.map("Secondary.TButton", background=[("disabled", "#f2f4fa"), ("active", "#edf2ff"), ("pressed", "#dfe8ff")],
              foreground=[("disabled", "#a5b0c8")], bordercolor=[("disabled", "#e0e5f0"), ("active", "#a8b9e8")])
        s.configure("Danger.TButton", background="#fff5f5", foreground=DANGER, bordercolor="#f1c5c5",
                    lightcolor="#fff5f5", darkcolor="#fff5f5", focusthickness=0, padding=(12, 6), font=(ff, 9))
        s.map("Danger.TButton", background=[("disabled", "#f7f8fb"), ("active", "#ffe9e9")],
              foreground=[("disabled", "#b9c1d2")], bordercolor=[("disabled", "#e5e8ef")])
        s.configure("Files.Treeview", background=CARD, fieldbackground=CARD, foreground=INK, rowheight=31,
                    font=(ff, 9), borderwidth=0, relief="flat")
        s.map("Files.Treeview", background=[("selected", PRIMARY_DARK)], foreground=[("selected", "#ffffff")])
        s.configure("Files.Treeview.Heading", background=SOFT, foreground=MUTED, font=(ff, 9), relief="flat", padding=(8, 7))
        s.map("Files.Treeview.Heading", background=[("active", "#e9edf9")])
        s.configure("Blue.Horizontal.TProgressbar", troughcolor="#dfe6f5", background=PRIMARY,
                    lightcolor=PRIMARY, darkcolor=PRIMARY, bordercolor="#dfe6f5", thickness=12)
        s.configure("TSizegrip", background=BG)

    # ------------------------------------------------------------------ 布局
    def _build(self):
        self.header = tk.Canvas(self.root, height=112, bg="#1b2c68", highlightthickness=0)
        self.header.pack(fill="x")
        self.header.bind("<Configure>", self._draw_header)

        outer = tk.Frame(self.root, bg=BG)
        outer.pack(fill="both", expand=True, padx=22, pady=(14, 10))

        # ---------- 歌曲列表卡片 ----------
        file_card = self.file_card = tk.Frame(
            outer, bg=CARD, highlightbackground=BORDER, highlightcolor=BORDER, highlightthickness=2)
        file_card.pack(fill="x")
        head = tk.Frame(file_card, bg=CARD)
        head.pack(fill="x", padx=18, pady=(13, 7))
        tk.Label(head, text="1", bg=CARD, fg=PRIMARY, font=("Segoe UI", 13, "bold")).pack(side="left")
        tk.Label(head, text="  选择歌曲", bg=CARD, fg=INK, font=(self.ff, 12, "bold")).pack(side="left")
        self.count_label = tk.Label(head, text="", bg=CARD, fg=MUTED, font=(self.ff, 9))
        self.count_label.pack(side="left", padx=(12, 0))
        for label, cmd in (("清空列表", self.clear_files), ("移除所选", self.remove_selected), ("＋ 添加文件夹", self.add_folder), ("＋ 添加歌曲", self.add_files)):
            b = ttk.Button(head, text=label, command=cmd,
                           style="Primary.TButton" if label == "＋ 添加歌曲" else "Secondary.TButton")
            b.pack(side="right", padx=(6, 0))
            self._reg(b)

        tree_wrap = tk.Frame(file_card, bg=CARD)
        tree_wrap.pack(fill="x", padx=18, pady=(2, 8))
        self.tree = ttk.Treeview(tree_wrap, columns=("name", "kind", "size", "status"), show="headings",
                                 style="Files.Treeview", height=7, selectmode="extended")
        for col, text, width, anchor in (("name", "文件名", 370, "w"), ("kind", "类型", 150, "w"),
                                         ("size", "大小", 92, "e"), ("status", "状态", 104, "center")):
            self.tree.heading(col, text=text, anchor=anchor)
            self.tree.column(col, width=width, minwidth=60, stretch=(col == "name"), anchor=anchor)
        self.tree.tag_configure("pending", foreground="#475467")
        self.tree.tag_configure("running", foreground=PRIMARY)
        self.tree.tag_configure("done", foreground=SUCCESS)
        self.tree.tag_configure("failed", foreground=DANGER)
        vsb = ttk.Scrollbar(tree_wrap, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side="left", fill="x", expand=True)
        vsb.pack(side="right", fill="y")
        self.tree.bind("<Double-1>", self._show_selected_detail)
        self.empty_hint = tk.Label(tree_wrap, text="列表为空  ·  点击右上方「添加歌曲」或「添加文件夹」开始",
                                   bg=CARD, fg="#8a94a6", font=(self.ff, 10))

        # ---------- 选项卡片 ----------
        opt_card = self.opt_card = tk.Frame(
            outer, bg=CARD, highlightbackground=BORDER, highlightcolor=BORDER, highlightthickness=2)
        opt_card.pack(fill="x", pady=(12, 0))
        ohead = tk.Frame(opt_card, bg=CARD)
        ohead.pack(fill="x", padx=18, pady=(12, 4))
        tk.Label(ohead, text="2", bg=CARD, fg=PRIMARY, font=("Segoe UI", 13, "bold")).pack(side="left")
        tk.Label(ohead, text="  输出与标签", bg=CARD, fg=INK, font=(self.ff, 12, "bold")).pack(side="left")

        outrow = tk.Frame(opt_card, bg=CARD)
        outrow.pack(fill="x", padx=18, pady=(7, 3))
        tk.Label(outrow, text="保存到", bg=CARD, fg=MUTED, font=(self.ff, 9), width=7, anchor="w").pack(side="left")
        self.out_var = tk.StringVar(value="")
        self.out_entry = tk.Entry(outrow, textvariable=self.out_var, bg="#fbfcff", fg=INK, relief="flat",
                                  highlightthickness=1, highlightbackground="#d3dcf0", highlightcolor=PRIMARY,
                                  font=(self.ff, 9), insertbackground=INK,
                                  selectbackground=SELECT_BG, selectforeground=SELECT_FG)
        self.out_entry.pack(side="left", fill="x", expand=True, ipady=5, padx=(4, 8))
        self.out_entry.bind("<FocusOut>", self._sync_out_dir_from_entry)
        self.out_entry.bind("<FocusIn>", self._on_out_entry_focus_in)
        self.out_entry.bind("<Leave>", self._on_out_entry_leave)
        self.out_entry.bind("<Button-1>", self._on_out_entry_click, add="+")
        self.out_entry.bind("<KeyPress>", self._on_out_entry_key, add="+")
        self._out_placeholder_shown = False
        self._show_output_dir_in_entry()
        b_browse = ttk.Button(outrow, text="浏览…", command=self.choose_out_dir, style="Secondary.TButton")
        b_browse.pack(side="left")
        self._reg(b_browse)

        fmtrow = tk.Frame(opt_card, bg=CARD)
        fmtrow.pack(fill="x", padx=18, pady=(5, 0))
        tk.Label(fmtrow, text="输出格式", bg=CARD, fg=MUTED, font=(self.ff, 9), width=7, anchor="w").pack(side="left")
        self._format_items = list(core.OUTPUT_FORMATS)
        self._format_labels = [item.label for item in self._format_items]
        self._format_by_label = {item.label: item.key for item in self._format_items}
        self.format_var = tk.StringVar(value=self._format_items[0].label)
        self.format_combo = ttk.Combobox(
            fmtrow, textvariable=self.format_var, values=self._format_labels, state="readonly",
            font=(self.ff, 9), width=31, height=min(10, len(self._format_labels)))
        self.format_combo.pack(side="left", padx=(4, 10))
        self.format_combo.bind("<<ComboboxSelected>>", self._on_format_selected)
        tk.Label(fmtrow, text="FLAC/WAV/AIFF/ALAC/WavPack/TTA 无损；MP3/AAC/OGG/OPUS 有损重编码",
                 bg=CARD, fg=MUTED, font=(self.ff, 8)).pack(side="left")
        self._reg(self.format_combo)

        checks1 = tk.Frame(opt_card, bg=CARD)
        checks1.pack(fill="x", padx=18, pady=(7, 0))
        checks2 = tk.Frame(opt_card, bg=CARD)
        checks2.pack(fill="x", padx=18, pady=(2, 0))
        self.var_lyrics = tk.BooleanVar(value=True)
        self.var_cover = tk.BooleanVar(value=True)
        self.var_tags = tk.BooleanVar(value=True)
        self.var_online = tk.BooleanVar(value=True)
        self.var_sidecar = tk.BooleanVar(value=True)
        self.var_overwrite = tk.BooleanVar(value=False)
        self.var_export = tk.BooleanVar(value=False)
        self.var_delete_source = tk.BooleanVar(value=False)
        self.checks: list[CheckMark] = []
        for key, text, var in (("embed_lyrics", "嵌入歌词", self.var_lyrics),
                               ("embed_cover", "嵌入专辑封面", self.var_cover),
                               ("write_tags", "写入歌曲信息", self.var_tags),
                               ("online_metadata", "联网补全信息", self.var_online)):
            cb = CheckMark(checks1, text, var, (self.ff, 9), tip_text=CHECK_TIPS[key],
                           tip_font=(self.tip_ff, TIP_FONT_SIZE), tip_wraplength=0, tip_anchor=checks2,
                           tip_area=opt_card, tip_on_show=self._tip_shown, tip_on_hide=self._tip_hidden,
                           on_click=lambda: self._set_active_region("options"))
            cb.pack(side="left", padx=(0, 18))
            self.checks.append(cb)
        for key, text, var in (("sidecar", "读取同目录 .lrc / 封面", self.var_sidecar),
                               ("overwrite", "覆盖同名输出", self.var_overwrite),
                               ("export_lyrics", "另外导出 .lrc 歌词", self.var_export),
                               ("delete_source", "转换后删除源文件", self.var_delete_source)):
            cb = CheckMark(checks2, text, var, (self.ff, 9), tip_text=CHECK_TIPS[key],
                           tip_font=(self.tip_ff, TIP_FONT_SIZE), tip_wraplength=0, tip_anchor=checks2,
                           tip_area=opt_card, tip_on_show=self._tip_shown, tip_on_hide=self._tip_hidden,
                           on_click=lambda: self._set_active_region("options"))
            cb.pack(side="left", padx=(0, 18))
            self.checks.append(cb)

        tip = ("默认「原样保留」：只解密并补标签，不重编码；输出版本不做有损转码。可在上方选择 FLAC/WAV/AIFF/ALAC/WavPack/TTA 等无损目标，或 MP3/AAC/OGG/OPUS 等有损格式；转码仅在本机进行，有损目标会降低音质，无损目标也不能恢复有损源已丢失的细节。"
               " 删除源文件不可恢复，只对转换成功的文件生效；失败、取消或被占用的文件会保留。")
        self.option_hint = tk.Label(opt_card, text=tip, bg=CARD, fg=MUTED, font=(self.ff, 8),
                                    justify="left", wraplength=980, anchor="w")
        self.option_hint.pack(fill="x", padx=18, pady=(6, 12))

        # ---------- 操作区 ----------
        action = tk.Frame(outer, bg=BG)
        action.pack(fill="x", pady=(13, 9))
        action.columnconfigure(1, weight=1)
        btns = tk.Frame(action, bg=BG)
        btns.grid(row=0, column=0, sticky="w")
        self.start_btn = tk.Button(btns, text="开始转换", command=self.start, bg=PRIMARY, fg="white",
                                   activebackground=PRIMARY_DARK, activeforeground="white", relief="flat", bd=0,
                                   font=(self.ff, 11, "bold"), padx=26, pady=10, cursor=CURSOR_HAND,
                                   disabledforeground="#eef1fb")
        self.start_btn.pack(side="left")
        self.stop_btn = tk.Button(btns, text="停止", command=self.stop, bg="#ffffff", fg=DANGER,
                                  activebackground="#ffecec", activeforeground=DANGER, relief="flat", bd=0,
                                  highlightthickness=1, highlightbackground="#efcaca", font=(self.ff, 10),
                                  padx=18, pady=10, state="disabled", cursor=CURSOR_NORMAL)
        self.stop_btn.pack(side="left", padx=(8, 0))
        self.open_btn = tk.Button(btns, text="打开输出文件夹", command=self.open_output, bg=BG, fg=PRIMARY,
                                  activebackground=BG, activeforeground=PRIMARY_DARK, relief="flat", bd=0,
                                   font=(self.ff, 9, "underline"), padx=8, pady=10, cursor=CURSOR_HAND)
        self.open_btn.pack(side="left", padx=(6, 0))

        prog_wrap = tk.Frame(action, bg=BG)
        prog_wrap.grid(row=0, column=1, sticky="ew", padx=(18, 0))
        self.status_var = tk.StringVar(value="就绪  ·  添加歌曲后点击「开始转换」")
        self.status_label = tk.Label(prog_wrap, textvariable=self.status_var, bg=BG, fg=MUTED,
                                     font=(self.ff, 9), anchor="w")
        self.status_label.pack(fill="x")
        self.pbar = ttk.Progressbar(prog_wrap, style="Blue.Horizontal.TProgressbar", mode="determinate",
                                    maximum=100, value=0)
        self.pbar.pack(fill="x", pady=(6, 0))

        # ---------- 日志卡片 ----------
        log_card = self.log_card = tk.Frame(
            outer, bg=CARD, highlightbackground=BORDER, highlightcolor=BORDER, highlightthickness=2)
        log_card.pack(fill="both", expand=True)
        lhead = tk.Frame(log_card, bg=CARD)
        lhead.pack(fill="x", padx=18, pady=(10, 3))
        tk.Label(lhead, text="转换记录", bg=CARD, fg=INK, font=(self.ff, 10, "bold")).pack(side="left")
        tk.Label(lhead, text="双击列表中的文件可查看路径 / 失败原因", bg=CARD, fg=MUTED, font=(self.ff, 8)).pack(side="left", padx=12)
        self._reg(ttk.Button(lhead, text="清空记录", command=self.clear_log, style="Secondary.TButton")).pack(side="right")

        txt_wrap = tk.Frame(log_card, bg=CARD)
        txt_wrap.pack(fill="both", expand=True, padx=18, pady=(0, 14))
        self.log = tk.Text(txt_wrap, bg="#fbfcff", fg="#3c465e", relief="flat", highlightthickness=1,
                            highlightbackground="#e5eaf4", highlightcolor="#e5eaf4", font=(self.ff, 9), wrap="word", padx=12, pady=8,
                           height=9, insertbackground=INK, spacing1=2, spacing3=2,
                           selectbackground=SELECT_BG, selectforeground=SELECT_FG,
                           inactiveselectbackground=SELECT_BG)
        lvsb = ttk.Scrollbar(txt_wrap, orient="vertical", command=self.log.yview)
        self.log.configure(yscrollcommand=lvsb.set)
        self.log.pack(side="left", fill="both", expand=True)
        lvsb.pack(side="right", fill="y")
        self.log.tag_configure("head", foreground=PRIMARY, font=(self.ff, 9, "bold"))
        self.log.tag_configure("ok", foreground=SUCCESS)
        self.log.tag_configure("err", foreground=DANGER)
        self.log.tag_configure("muted", foreground=MUTED)
        # 让文字选区盖过各条日志的标签前景色，选中文字统一为白字深蓝底。
        self.log.tag_raise("sel")
        self.log.configure(state="disabled")
        self._log(f"欢迎使用 {APP_TITLE}。\n", "head")
        self._log("支持 QQ 音乐、网易云（NCM）、酷狗/酷我加密音频，以及常见普通音频/视频。\n", "muted")
        self._log("默认原样保留、不重编码；选择转码目标可导出 FLAC/MP3/M4A/OGG/OPUS/WAV/ALAC 等。\n", "muted")
        # 启动后停留在欢迎日志顶部，保证三条提示从第一行完整显示。
        self.log.yview_moveto(0.0)

    def _reg(self, w):
        # 运行中需要临时禁用/恢复的控件由 _set_busy 统一管理
        if not hasattr(self, "_busy_widgets"):
            self._busy_widgets = []
        self._busy_widgets.append(w)
        return w

    def _draw_header(self, event=None):
        c = self.header
        w = max(600, c.winfo_width() or 1080)
        c.delete("all")
        c1, c2 = (20, 37, 92), (52, 99, 214)
        bands = 72
        for i in range(bands):
            t = i / (bands - 1)
            col = "#%02x%02x%02x" % tuple(int(c1[j] + (c2[j] - c1[j]) * t) for j in range(3))
            x0 = int(w * i / bands)
            x1 = int(w * (i + 1) / bands) + 1
            c.create_rectangle(x0, 0, x1, 112, fill=col, outline=col)
        c.create_oval(w - 310, -140, w - 30, 180, outline="#5779e8", width=2)
        c.create_oval(w - 220, -70, w - 70, 90, outline="#7392f1", width=2)
        c.create_oval(w - 455, 66, w - 447, 74, fill="#5eead4", outline="")
        c.create_text(28, 40, text=APP_TITLE, anchor="w", fill="#ffffff", font=(self.ff, 23, "bold"))
        c.create_text(30, 79, text="解密平台加密音频   ·   原始音质直存   ·   歌词 / 封面 / 歌曲信息一次写好",
                      anchor="w", fill=HINT_ON_DARK, font=(self.ff, 10))
        c.create_text(w - 34, 35, text="本地处理  ·  不转码  ·  不压缩", anchor="e", fill=HINT_ON_DARK, font=(self.ff, 9))
        # 四个平台图标：18px 与旧徽标同尺寸，使用高分辨率源图超采样缩小，
        # 保留官方配色与辨识度；各自放在对应平台名称的正上方。
        try:
            if not hasattr(self, "_header_platform_icons"):
                self._header_platform_icons = {
                    key: tk.PhotoImage(file=str(ROOT / "assets" / f"platform_{key}_18.png"))
                    for key, _label in HEADER_PLATFORMS
                }
            icon_row = self._header_ui_font
            gap = icon_row.measure("  ")
            total = sum(icon_row.measure(label) for _key, label in HEADER_PLATFORMS) + gap * (len(HEADER_PLATFORMS) - 1)
            x = w - 34 - total
            for key, label in HEADER_PLATFORMS:
                label_w = icon_row.measure(label)
                c.create_image(x + label_w // 2, 65, anchor="s", image=self._header_platform_icons[key])
                c.create_text(x, 78, text=label, anchor="w", fill=HINT_ON_DARK, font=(self.ff, 9))
                x += label_w + gap
        except tk.TclError:
            # 极端情况下资源缺失时仍保留清楚的名称，绝不退回旧黄色徽标。
            c.create_text(w - 34, 68, text="QQ音乐  网易云  酷狗  酷我", anchor="e",
                          fill=HINT_ON_DARK, font=(self.ff, 9))

    def _bind_shortcuts(self):
        self.root.bind("<Control-o>", lambda e: self.add_files())
        self.root.bind("<Delete>", lambda e: self.remove_selected())
        self.root.bind("<F5>", lambda e: self.start())
        self.out_entry.bind("<Return>", lambda e: self._sync_out_dir_from_entry())

    # ------------------------------------------------------------------ 提示 / 失焦
    def _set_active_region(self, region: str | None):
        """显式标出当前选中的界面区域；None 表示焦点在路径框或区域外。"""
        if region not in ("files", "options", "log"):
            region = None
        self._active_region = region
        cards = {
            "files": getattr(self, "file_card", None),
            "options": getattr(self, "opt_card", None),
            "log": getattr(self, "log_card", None),
        }
        for name, card in cards.items():
            if card is None:
                continue
            color = PRIMARY_DARK if name == region else BORDER
            try:
                card.configure(highlightbackground=color, highlightcolor=color)
            except tk.TclError:
                pass

    def _region_for_widget(self, widget) -> str | None:
        """返回控件所在的可选中区域；路径框本身不算选项区域。"""
        if widget is getattr(self, "out_entry", None):
            return None
        current = widget
        while current is not None:
            if current is getattr(self, "file_card", None):
                return "files"
            if current is getattr(self, "opt_card", None):
                return "options"
            if current is getattr(self, "log_card", None):
                return "log"
            current = getattr(current, "master", None)
        return None

    def _defocus_out_entry(self):
        """点击输入框之外时，立即收起占位提示并提交路径。"""
        try:
            if self.root.focus_get() is self.out_entry:
                self.root.focus_set()
        except (tk.TclError, KeyError):
            pass
        try:
            self._sync_out_dir_from_entry()
        except Exception:
            pass

    def _on_any_press(self, event):
        try:
            widget = event.widget
            if widget is self.out_entry:
                self._set_active_region(None)
                return
            top = widget.winfo_toplevel()
        except (tk.TclError, AttributeError, KeyError):
            return
        if top is not self.root:
            return
        # 选项的 CheckMark 在自己的点击回调里已切走焦点；
        # 其余按钮、标签、空白、滚动条统一在这里处理。
        self._defocus_out_entry()
        self._set_active_region(self._region_for_widget(widget))

    def _flash_section_hint(self, text: str, milliseconds: int = 6500):
        """在底部灰色状态行显示区域说明，不遮挡按钮、标签或转换记录。"""
        previous = self.status_var.get()
        if previous == getattr(self, "_section_hint_text", None):
            previous = getattr(self, "_section_hint_previous", previous)
        try:
            if getattr(self, "_section_hint_after", None) is not None:
                self.root.after_cancel(self._section_hint_after)
        except tk.TclError:
            pass
        self._section_hint_previous = previous
        self._section_hint_text = text
        self.status_var.set(text)

        def restore():
            self._section_hint_after = None
            try:
                if self.status_var.get() == text:
                    self.status_var.set(previous)
            except tk.TclError:
                pass

        self._section_hint_after = self.root.after(milliseconds, restore)

    def _on_tree_click(self, event):
        self._set_active_region("files")
        self._defocus_out_entry()
        try:
            region = self.tree.identify_region(event.x, event.y)
            row = self.tree.identify_row(event.y)
        except tk.TclError:
            return
        # 点击实际歌曲行时保留正常选中行为，不在该区域弹说明。
        if row and region in ("tree", "cell"):
            return
        self._flash_section_hint(SECTION_TIPS["files"])

    def _on_region_click(self, event, text: str, *, surface: str = CARD, wraplength: int = 620,
                         region: str | None = None):
        if region:
            self._set_active_region(region)
        self._defocus_out_entry()
        # 说明放进底部状态提示行：不透明、不覆盖任何按钮/标签/转换记录。
        self._flash_section_hint(text)

    def _bind_click_hints(self):
        """让三大区域的空白处可点击显示说明，并让路径输入框点击外部即失焦。"""
        seen: set[str] = set()

        def bind(widget, text: str, *, surface: str = CARD, wraplength: int = 620,
                 region: str | None = None):
            if str(widget) in seen:
                return
            seen.add(str(widget))
            widget.bind(
                "<Button-1>",
                lambda e, t=text, s=surface, w=wraplength, r=region: self._on_region_click(
                    e, t, surface=s, wraplength=w, region=r),
                add="+",
            )

        def walk(widget, text: str, *, surface: str = CARD, wraplength: int = 620,
                 region: str | None = None):
            if isinstance(widget, CheckMark):
                return
            if widget is self.out_entry or widget is self.tree or widget is self.log:
                return
            if isinstance(widget, (tk.Frame, tk.Label)):
                bind(widget, text, surface=surface, wraplength=wraplength, region=region)
            try:
                children = widget.winfo_children()
            except tk.TclError:
                return
            for child in children:
                walk(child, text, surface=surface, wraplength=wraplength, region=region)

        walk(self.file_card, SECTION_TIPS["files"], wraplength=620, region="files")
        # 有歌曲行时 Treeview 会盖住 empty_hint；独立绑定它处理点击空白与表头。
        self.tree.bind("<Button-1>", self._on_tree_click, add="+")
        walk(self.opt_card, SECTION_TIPS["options"], surface=CARD, wraplength=620, region="options")
        walk(self.log_card, SECTION_TIPS["log"], surface="#fbfcff", wraplength=680, region="log")
        bind(self.log, SECTION_TIPS["log"], surface="#fbfcff", wraplength=680, region="log")

        # 除了文本框/复选框等已单独处理的控件，其余按钮、滚动条、标题、
        # 空白帧也用显式绑定保证：即使控件类绑定截住了事件，点击仍会
        # 点亮它所在的区域。这里只负责选中状态，不改变控件自身的功能。
        def bind_selection(widget, region: str):
            if widget is self.out_entry or isinstance(widget, CheckMark):
                return
            widget.bind("<ButtonPress-1>", lambda _e, r=region: self._set_active_region(r), add="+")
            try:
                for child in widget.winfo_children():
                    bind_selection(child, region)
            except tk.TclError:
                pass

        for region, card in (("files", self.file_card), ("options", self.opt_card), ("log", self.log_card)):
            bind_selection(card, region)
        self.root.bind_all("<ButtonPress-1>", self._on_any_press, add="+")

    # ------------------------------------------------------------------ 文件列表
    def _refresh_count(self):
        n = len(self.items)
        self.count_label.configure(text=f"已选 {n} 个文件" if n else "")
        self.empty_hint.place(relx=0.5, rely=0.52, anchor="center")
        if n:
            self.empty_hint.place_forget()

    def _kind_label(self, p: Path) -> tuple[str, str | None]:
        try:
            return core.KIND_LABELS.get(core.detect_kind(p), "未知"), None
        except Exception as e:
            return "无法识别", str(e)

    def _add_paths(self, paths: list[str | Path]):
        added = 0
        skipped: list[str] = []
        for raw in paths:
            p = Path(raw).resolve()
            if not p.is_file():
                continue
            key = str(p).lower()
            if any(str(x["path"]).lower() == key for x in self.items.values()):
                continue
            kind, err = self._kind_label(p)
            if err:
                skipped.append(p.name)
                continue
            self._iid += 1
            iid = str(self._iid)
            try:
                size = core.human_size(p.stat().st_size)
            except Exception:
                size = "?"
            self.items[iid] = {"path": p, "kind": kind, "report": None}
            self.tree.insert("", "end", iid=iid, values=(p.name, kind, size, "待转换"), tags=("pending",))
            added += 1
        self._refresh_count()
        if skipped and len(skipped) <= 6:
            self._log("已跳过无法识别的文件：" + "、".join(skipped) + "\n", "muted")
        elif skipped:
            self._log(f"已跳过 {len(skipped)} 个无法识别的文件。\n", "muted")
        return added

    def add_files(self):
        if self.running:
            return
        patterns = " ".join(f"*{e}" for e in sorted(EXTS))
        types = [("支持的音频", patterns), ("QQ音乐加密音频", "*.mflac *.mflac0 *.mgg *.mgg0 *.mgg1 *.mggl *.mmp4 *.qmcflac *.qmcogg *.qmc0 *.qmc2 *.qmc3 *.tkm"),
                 ("网易云 NCM", "*.ncm"), ("酷狗 / 酷我", "*.kgm *.kgma *.vpr *.kwm"),
                 ("普通音频/视频", " ".join(f"*{e}" for e in sorted(core.PLAIN_EXTS | core.EXTRA_INPUT_EXTS))), ("所有文件", "*.*")]
        names = filedialog.askopenfilenames(parent=self.root, title="选择加密音频或普通音频", filetypes=types)
        if not names:
            return
        n = self._add_paths(list(names))
        if n:
            self.status_var.set(f"已添加 {n} 个文件，点击「开始转换」")

    def add_folder(self):
        if self.running:
            return
        d = filedialog.askdirectory(parent=self.root, title="选择包含音乐的文件夹", mustexist=True)
        if not d:
            return
        rootdir = Path(d)
        found = []
        try:
            for x in rootdir.rglob("*"):
                try:
                    if x.is_file() and (x.suffix.lower() in EXTS or x.name.lower().endswith((".kgm.flac", ".vpr.flac"))):
                        found.append(x)
                except OSError:
                    pass
        except Exception as e:
            messagebox.showerror(APP_TITLE, f"扫描文件夹失败：{e}")
            return
        found.sort(key=lambda x: str(x).lower())
        n = self._add_paths(found)
        if not found:
            messagebox.showinfo(APP_TITLE, "这个文件夹（含子文件夹）里没有找到支持的音频文件。")
        else:
            self._log(f"从文件夹「{rootdir.name}」发现 {len(found)} 个音频，新增 {n} 个。\n", "muted")
            self.status_var.set(f"已添加 {n} 个文件，点击「开始转换」")

    def remove_selected(self):
        if self.running:
            return
        sel = self.tree.selection()
        for iid in sel:
            if iid in self.items:
                self.tree.delete(iid)
                self.items.pop(iid, None)
        self._refresh_count()
        if sel:
            self.status_var.set("已移除所选文件")

    def clear_files(self):
        if self.running or not self.items:
            return
        for iid in list(self.items):
            self.tree.delete(iid)
        self.items.clear()
        self._refresh_count()
        self.pbar.configure(value=0)
        self.status_var.set("就绪  ·  添加歌曲后点击「开始转换」")

    def _show_selected_detail(self, event=None):
        iid = self.tree.focus()
        if not iid or iid not in self.items:
            return
        it = self.items[iid]
        rep = it.get("report")
        lines = [f"文件：{it['path']}", f"类型：{it['kind']}", f"状态：{self.tree.item(iid, 'values')[3]}"]
        if rep is not None:
            if rep.ok:
                lines += [f"输出：{rep.output}", f"大小：{core.human_size(rep.output_size)}    耗时：{rep.elapsed:.1f} 秒"]
                if rep.title or rep.artist:
                    lines.append(f"曲目：{rep.artist or '未知歌手'} - {rep.title or '未知标题'}")
                if rep.lyrics_embedded:
                    lines.append(f"歌词：{rep.lyric_source or '已嵌入'}")
                if rep.cover_embedded:
                    lines.append(f"封面：{rep.cover_source or '已嵌入'}")
                if rep.transcoded:
                    lines.append(f"输出格式：{rep.target_label}（已用内置 FFmpeg 重新编码）")
                elif rep.audio_frames_untouched:
                    lines.append("音频校验：写标签前后 FLAC 音频帧 SHA-256 与 STREAMINFO MD5 完全一致")
                if rep.source_deleted:
                    lines.append(f"源文件：已删除（释放 {core.human_size(rep.source_size)}）")
            elif rep.error:
                lines += ["", "失败原因：", rep.error]
            if rep.log:
                lines += ["", "详细日志：", rep.log]
            if rep.warnings:
                lines += ["", "提示："] + ["· " + w for w in rep.warnings]
        messagebox.showinfo("文件详情", "\n".join(lines), parent=self.root)

    # ------------------------------------------------------------------ 输出目录
    def _is_default_output_dir(self, p=None) -> bool:
        try:
            cand = Path(self.output_dir if p is None else p).expanduser().resolve()
            return os.path.normcase(str(cand)) == os.path.normcase(str(core.DEFAULT_OUTPUT_DIR.resolve()))
        except Exception:
            return False

    def _show_output_dir_in_entry(self):
        """默认输出不显示具体盘符路径，只以灰字显示说明；自定义目录才显示路径。"""
        if self._is_default_output_dir():
            self.out_var.set(OUTPUT_PLACEHOLDER)
            self.out_entry.configure(fg=PLACEHOLDER_FG)
            self._out_placeholder_shown = True
        else:
            self.out_var.set(str(self.output_dir))
            self.out_entry.configure(fg=INK)
            self._out_placeholder_shown = False

    def _on_out_entry_focus_in(self, _event=None):
        # 进入输入框时清掉灰色占位文字；不输入直接离开时由 FocusOut 恢复提示。
        self._set_active_region(None)
        if self._out_placeholder_shown:
            self.out_var.set("")
            self.out_entry.configure(fg=INK)
            self._out_placeholder_shown = False

    def _on_out_entry_leave(self, _event=None):
        """鼠标离开空白输入框时也恢复灰色提示（不必先点击其他控件）。"""
        if self.running or self._out_placeholder_shown:
            return
        if not self.out_var.get().strip():
            self._sync_out_dir_from_entry()

    def _on_out_entry_click(self, _event=None):
        """提示文字还在但输入框已持有焦点时，再次点击同样要清掉提示。"""
        self._set_active_region(None)
        if self._out_placeholder_shown:
            self.out_var.set("")
            self.out_entry.configure(fg=INK)
            self._out_placeholder_shown = False

    def _on_out_entry_key(self, _event=None):
        if self._out_placeholder_shown:
            self.out_var.set("")
            self.out_entry.configure(fg=INK)
            self._out_placeholder_shown = False

    def _sync_out_dir_from_entry(self, _event=None):
        s = self.out_var.get().strip().strip('"')
        if not s or s == OUTPUT_PLACEHOLDER:
            self.output_dir = core.DEFAULT_OUTPUT_DIR
        else:
            p = Path(s).expanduser()
            if not p.is_absolute():
                p = core.TOP_DIR / p
            self.output_dir = p
        self._show_output_dir_in_entry()

    def choose_out_dir(self):
        if self.running:
            return
        self._sync_out_dir_from_entry()
        try:
            self.output_dir.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        d = filedialog.askdirectory(parent=self.root, title="选择输出文件夹", initialdir=str(self.output_dir) if self.output_dir.exists() else str(Path.home()))
        if d:
            self.output_dir = Path(d)
            self._show_output_dir_in_entry()
            self._save_settings()

    def open_output(self):
        self._sync_out_dir_from_entry()
        d = Path(self.output_dir).expanduser()
        try:
            d.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            messagebox.showwarning(APP_TITLE, f"无法准备输出文件夹：\n{d}\n\n{exc}", parent=self.root)
            return
        try:
            d = d.resolve()
        except OSError:
            pass
        old = getattr(self, "_output_window", None)
        if old is not None:
            try:
                alive = bool(old.win.winfo_exists())
            except tk.TclError:
                alive = False
            if alive:
                try:
                    same = os.path.normcase(str(old.path.resolve())) == os.path.normcase(str(d))
                except OSError:
                    same = False
                if same:
                    old.path = d
                    old.refresh()
                    old.win.deiconify()
                    old.win.lift()
                    old.win.focus_set()
                    return
                old.close()
            else:
                self._output_window = None
        try:
            self._output_window = OutputFolderWindow(self, d)
            self._output_window.win.lift()
            self._output_window.win.focus_set()
        except Exception as exc:
            self._output_window = None
            messagebox.showerror(APP_TITLE, f"无法显示输出文件夹：\n{d}\n\n{exc}", parent=self.root)

    # ------------------------------------------------------------------ 日志
    def _log(self, text: str, tag: str | None = None):
        self.log.configure(state="normal")
        self.log.insert("end", text, tag if tag else ())
        self.log.see("end")
        self.log.configure(state="disabled")

    def clear_log(self):
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")

    # ------------------------------------------------------------------ 运行 / 队列
    def _on_format_selected(self, _event=None):
        """切换目标格式后仅刷新状态栏，不弹窗、不打断已选文件。"""
        key = self._format_by_key()
        item = core.OUTPUT_FORMAT_BY_KEY[key]
        self.status_var.set(f"输出格式：{item.label}  ·  {item.description}")

    def _format_by_key(self) -> str:
        return self._format_by_label.get(self.format_var.get(), "original")

    def _set_busy(self, busy: bool):
        self.running = busy
        for w in self._busy_widgets:
            try:
                if w is self.format_combo:
                    w.configure(state="disabled" if busy else "readonly")
                else:
                    w.configure(state="disabled" if busy else "normal")
            except Exception:
                pass
        for cb in self.checks:
            cb.set_enabled(not busy)
        self.out_entry.configure(state="disabled" if busy else "normal")
        self.start_btn.configure(bg="#aebbe1" if busy else PRIMARY)
        self._set_action_button_enabled(self.start_btn, not busy)
        self._set_action_button_enabled(self.stop_btn, busy)
        try:
            self.tree.configure(selectmode="none" if busy else "extended")
        except Exception:
            pass

    def _set_action_button_enabled(self, button: tk.Button, enabled: bool) -> None:
        """先切换真实系统指针，再切换按钮状态，保证指针停在按钮上也会立即刷新。"""
        cursor = CURSOR_HAND if enabled else CURSOR_NORMAL
        try:
            # Tk 在部分 Windows 版本里不会为同一批次的 state/cursor 更新重设鼠标图标。
            # 先单独设置 cursor 并处理 idle 事件，让系统光标立刻变化。
            button.configure(cursor=cursor)
            self.root.update_idletasks()
            button.configure(state="normal" if enabled else "disabled")
            self.root.update_idletasks()
        except tk.TclError:
            pass

    def stop(self):
        if not self.running:
            return
        self.cancel_event.set()
        self._set_action_button_enabled(self.stop_btn, False)
        self.status_var.set("正在停止：当前文件完成后停止…")

    def start(self):
        if self.running:
            return
        if not self.items:
            messagebox.showinfo(APP_TITLE, "请先添加要转换的歌曲文件。")
            return
        self._sync_out_dir_from_entry()
        out_dir = self.output_dir.expanduser()
        if self.var_delete_source.get() and not messagebox.askyesno(
                APP_TITLE,
                "你已勾选「转换后删除源文件」。\n\n"
                "只有成功生成输出文件后才会删除对应的源文件；失败或取消时会保留。\n"
                "删除后无法恢复（不进回收站）。\n\n确定继续转换吗？",
                parent=self.root):
            return
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
            probe = out_dir / ".write_test_music_converter"
            probe.write_bytes(b"ok")
            probe.unlink()
        except Exception as e:
            messagebox.showerror(APP_TITLE, f"输出文件夹无法写入：\n{out_dir}\n\n{e}\n\n请换一个文件夹。")
            return
        self._save_settings()
        opts = core.ConverterOptions(
            embed_lyrics=self.var_lyrics.get(), embed_cover=self.var_cover.get(), embed_tags=self.var_tags.get(),
            overwrite=self.var_overwrite.get(), online_metadata=self.var_online.get(), use_sidecar=self.var_sidecar.get(),
            export_lyrics=self.var_export.get(), delete_source=self.var_delete_source.get(),
            output_format=self._format_by_key())
        jobs = [(iid, it["path"]) for iid, it in self.items.items()]
        self.results = []
        self.cancel_event = threading.Event()
        for iid, _ in jobs:
            self.items[iid]["report"] = None
            self.tree.item(iid, values=(self.tree.set(iid, "name"), self.tree.set(iid, "kind"), self.tree.set(iid, "size"), "等待中"), tags=("pending",))
        self.pbar.configure(value=0)
        self._log("\n" + "═" * 56 + "\n", "muted")
        target = core.OUTPUT_FORMAT_BY_KEY[opts.output_format]
        self._log(f"开始批量转换：{len(jobs)} 个文件 → {out_dir}  ·  输出格式：{target.label}\n", "head")
        self._set_busy(True)
        self.status_var.set(f"准备转换 {len(jobs)} 个文件…")
        self.worker = threading.Thread(target=self._work, args=(jobs, out_dir, opts), daemon=True)
        self.worker.start()

    def _work(self, jobs, out_dir: Path, opts):
        total = len(jobs)
        ok = 0
        for idx, (iid, src) in enumerate(jobs, 1):
            if self.cancel_event.is_set():
                self.queue.put(("cancel", iid, idx, total))
                break
            self.queue.put(("start", iid, idx, total))
            state = {"t": 0.0}

            def progress(cur, tot, text, _idx=idx, _state=state, _total=total):
                now = time.monotonic()
                if now - _state["t"] > 0.08 or cur >= tot:
                    _state["t"] = now
                    self.queue.put(("progress", _idx, _total, cur, tot, text))

            try:
                rep = core.convert_file(src, out_dir, opts, progress=progress)
            except Exception as exc:  # convert_file 本身不抛，但防御性处理
                rep = core.ConversionReport(source=str(src), error=f"内部错误：{exc}", log=traceback.format_exc())
            if rep.ok:
                ok += 1
            self.queue.put(("done", iid, idx, total, rep))
        self.queue.put(("finished", ok, total))

    def _poll_queue(self):
        try:
            while True:
                msg = self.queue.get_nowait()
                kind = msg[0]
                if kind == "start":
                    _, iid, idx, total = msg
                    if iid in self.items:
                        self.tree.item(iid, values=(self.tree.set(iid, "name"), self.tree.set(iid, "kind"), self.tree.set(iid, "size"), "转换中…"), tags=("running",))
                        self.tree.see(iid)
                        self.status_var.set(f"正在转换  {idx}/{total}  ·  {self.items[iid]['path'].name}")
                    self.pbar.configure(value=max(0, (idx - 1) / max(1, total) * 100))
                elif kind == "progress":
                    _, idx, total, cur, tot, text = msg
                    frac = cur / tot if tot else 0
                    self.pbar.configure(value=max(0, (idx - 1 + min(1.0, max(0.0, frac))) / max(1, total) * 100))
                    self.status_var.set(f"正在转换  {idx}/{total}  ·  {str(text).strip()}")
                elif kind == "done":
                    _, iid, idx, total, rep = msg
                    self.results.append(rep)
                    if iid in self.items:
                        self.items[iid]["report"] = rep
                        status = "完成" if rep.ok else "失败"
                        self.tree.item(iid, values=(self.tree.set(iid, "name"), self.tree.set(iid, "kind"), self.tree.set(iid, "size"), status), tags=("done" if rep.ok else "failed",))
                        self.tree.see(iid)
                    self._report_to_log(idx, total, rep)
                    self.pbar.configure(value=idx / max(1, total) * 100)
                elif kind == "cancel":
                    _, iid, idx, total = msg
                    self._log("已停止，后续文件未转换。\n", "err")
                elif kind == "finished":
                    _, ok, total = msg
                    self._finish(ok, total)
        except queue.Empty:
            pass
        except Exception:
            self._log("界面刷新异常：\n" + traceback.format_exc(), "err")
        self.root.after(80, self._poll_queue)

    def _report_to_log(self, idx, total, rep):
        head = f"[{idx}/{total}] {Path(rep.source).name}\n"
        if rep.ok:
            self._log(head, "head")
            out = Path(rep.output)
            self._log(f"  ✓ 转换成功：{out.name}\n", "ok")
            self._log(f"    输出位置：{out.parent}\n", "muted")
            self._log(f"    输入 {core.human_size(rep.source_size)} → 输出 {core.human_size(rep.output_size)}，耗时 {rep.elapsed:.1f} 秒\n")
            bits = []
            if rep.lyrics_embedded:
                bits.append("歌词✓")
            if rep.cover_embedded:
                bits.append("封面✓")
            if rep.fields_embedded:
                bits.append("标签：" + "、".join(rep.fields_embedded))
            if bits:
                self._log("    " + "  |  ".join(bits) + "\n")
            if rep.transcoded:
                self._log(f"    输出格式：{rep.target_label}（已用内置 FFmpeg 重新编码）。\n", "muted")
            elif rep.audio_frames_untouched:
                self._log("    音频帧校验：写标签前后 SHA-256 与 STREAMINFO MD5 一致，未重编码。\n", "ok")
            if rep.source_deleted:
                self._log(f"    已删除源文件：{Path(rep.source).name}（释放 {core.human_size(rep.source_size)}）\n", "muted")
            for w in rep.warnings:
                self._log("    [提示] " + w + "\n", "muted")
        else:
            self._log(head, "head")
            self._log("  ✗ 失败：" + (rep.error or "未知错误") + "\n", "err")
            for w in rep.warnings:
                self._log("    [提示] " + w + "\n", "muted")
        self._log("\n")

    def _finish(self, ok: int, total: int):
        self._set_busy(False)
        failed = len(self.results) - ok
        if self.cancel_event.is_set() and len(self.results) < total:
            self.status_var.set(f"已停止：已成功 {ok} 个" + (f"，失败 {failed} 个" if failed else "") + f"，未处理 {total - len(self.results)} 个")
            return
        self.pbar.configure(value=100)
        if failed == 0:
            self.status_var.set(f"全部完成  ·  成功 {ok} 个文件  ·  输出位置：{self.output_dir}")
            self._log(f"全部完成：{ok}/{total} 个成功。\n", "ok")
            messagebox.showinfo(APP_TITLE, f"转换完成！\n\n成功 {ok} 个，失败 0 个。\n\n输出文件夹：\n{self.output_dir}\n\n是否打开输出文件夹？", parent=self.root)
            self.open_output()
        else:
            self.status_var.set(f"处理结束  ·  成功 {ok} 个，失败 {failed} 个  ·  双击列表中的失败项查看原因")
            self._log(f"处理结束：成功 {ok}，失败 {failed}。\n", "err")
            messagebox.showwarning(APP_TITLE, f"处理结束：成功 {ok} 个，失败 {failed} 个。\n\n请双击列表中状态为「失败」的文件查看原因。\n\n输出文件夹：\n{self.output_dir}", parent=self.root)

    def _on_close(self):
        if self.running:
            if not messagebox.askyesno(APP_TITLE, "转换仍在进行。确定退出吗？\n（当前文件可能只完成一部分，不会留下损坏的正式输出。）", parent=self.root):
                return
            self.cancel_event.set()
        self._save_settings()
        stop_open_in_explorer_broker()
        self.root.destroy()


def main():
    if core.IMPORT_ERROR:
        r = tk.Tk()
        r.withdraw()
        messagebox.showerror(APP_TITLE, "运行环境不完整，无法启动：\n" + core.IMPORT_ERROR + "\n\n请确认整个文件夹完整，并通过根目录的「启动转换器.bat」运行。")
        r.destroy()
        return 1
    try:
        root = tk.Tk()
        App(root)
        root.mainloop()
        return 0
    except Exception as exc:
        try:
            messagebox.showerror(APP_TITLE, "启动失败：\n" + traceback.format_exc())
        except Exception:
            print(traceback.format_exc())
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
