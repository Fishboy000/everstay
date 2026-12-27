# -*- coding: utf-8 -*-
"""
api_brain 图形管理端 v1
========================
QQ 分身 API 大脑(插件系统)的可视化管理工具：
  - 一键启停大脑、查看全链路状态(QQ/NapCat/Bridge/brain)
  - 切换 API 插件(providers/) 与人格插件(personas/)
  - 编辑 provider 参数(base_url/model/key/temperature...)
  - 记忆模块开关与触发参数
  - 发消息全链路测试(不依赖真实 QQ 消息)
  - 查看 bridge / NapCat 日志
"""
import json

# 开源解耦 W4：实例身份（QQ/昵称/人格清单）一律从配置动态读，不再硬编码。
def _persona_key_options():
    """personas/*.json 的键名清单（面板下拉用）。"""
    try:
        d = Path(__file__).resolve().parent / "personas"
        ks = sorted(p.stem for p in d.glob("*.json"))
        return ks or ["_example"]
    except Exception:
        return ["_example"]

def _gui_qq_pairs():
    """测试发信下拉：从 brain_config.json 读主号与昵称映射。"""
    try:
        bc = json.loads((Path(__file__).resolve().parent / "brain_config.json").read_text(encoding="utf-8"))
        nm = {str(k): str(v) for k, v in ((bc.get("memory") or {}).get("nickname_map") or {}).items()}
        main = str((bc.get("user") or {}).get("qq_id") or "")
        if main and main not in nm:
            nm[main] = "主号"
        pairs = ["%s (%s)" % (k, v) for k, v in nm.items()]
        return pairs or ["888888 (测试号)"]
    except Exception:
        return ["888888 (测试号)"]
import os
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import ttk, messagebox, simpledialog
from xlib.xio import _atomic_write_json

BASE = Path(__file__).resolve().parent
ROOT = BASE.parent  # 项目根（可搬迁改造 §3）
CFG_PATH = BASE / "brain_config.json"
PROV_DIR = BASE / "providers"
PERS_DIR = BASE / "personas"
NAPCAT_DIR = ROOT / "NapCat"
PYW = str(ROOT / "python311" / "pythonw.exe")
NAPCAT_LOG = NAPCAT_DIR / "bridge.log"

APP_TITLE = "QQ 分身 · API 大脑管理端"
FONT = ("Microsoft YaHei UI", 10)


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return default


def write_json(path, obj):
    _atomic_write_json(Path(path), obj)


def run_cmd(args):
    try:
        r = subprocess.run(args, capture_output=True, text=True,
                           encoding="utf-8", errors="ignore",
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=8)
        return r.stdout + r.stderr
    except Exception as e:
        return str(e)


class _Tooltip:
    """极简悬浮提示（仅随鼠标的 Toplevel 提示条，不新增窗口）。"""

    def __init__(self, widget):
        self.widget = widget
        self.tip = None
        self.text = ""
        widget.bind("<Enter>", self._show, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<Button-1>", self._hide, add="+")

    def set(self, text):
        self.text = text or ""

    def _show(self, _e=None):
        if not self.text or self.tip is not None:
            return
        try:
            x = self.widget.winfo_rootx() + 18
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6
            self.tip = tk.Toplevel(self.widget)
            self.tip.wm_overrideredirect(True)
            self.tip.wm_geometry("+%d+%d" % (x, y))
            lb = tk.Label(self.tip, text=self.text, justify="left", bg="#fff8e1",
                          fg="#5d4037", relief="solid", borderwidth=1, padx=8, pady=6,
                          wraplength=560, font=("Microsoft YaHei UI", 9))
            lb.pack()
        except Exception:
            self.tip = None

    def _hide(self, _e=None):
        if self.tip is not None:
            try:
                self.tip.destroy()
            except Exception:
                pass
            self.tip = None


def _compose_brain_state(running, warn_count):
    """顶栏文案组合（纯函数，便于自测）。warn_count==0 与原文案完全一致。"""
    if not running:
        return "○ 大脑未运行", "#888"
    if warn_count > 0:
        return "● 大脑运行中 · %d 条告警" % warn_count, "#e67e00"
    return "● 大脑运行中", "#2e7d32"


def ps_query():
    """一次取回需要关注的进程命令行，返回 [{pid,name,cmd}]"""
    cmd = "Get-CimInstance Win32_Process | Where-Object { $_.Name -match '^(QQ|QQEX|NapCatWinBootMain|pythonw|python)\\.exe$' } | Select-Object ProcessId,Name,CommandLine | ConvertTo-Json -Compress"
    out = run_cmd(["powershell", "-NoProfile", "-Command", cmd])
    out = out.strip()
    if not out:
        return []
    try:
        arr = json.loads(out)
        if isinstance(arr, dict):
            arr = [arr]
        return arr
    except Exception:
        return []


def netstat_listen(port):
    out = run_cmd(["netstat", "-ano"])
    for line in out.splitlines():
        if f":{port}" in line and "LISTENING" in line:
            return True
    return False


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(APP_TITLE)
        self.geometry("1080x720")
        self.minsize(960, 620)
        self.option_add("*Font", FONT)
        self.after_id = None
        self._build_ui()
        self.load_all_config()
        self.refresh_status()
        self._refresh_boot_options()

        self._auto_refresh()

    # ---------- UI ----------
    def _build_ui(self):
        pad = {"padx": 6, "pady": 4}

        top = ttk.Frame(self)
        top.pack(side="top", fill="x", padx=10, pady=8)
        ttk.Label(top, text="API 大脑插件系统", font=("Microsoft YaHei UI", 14, "bold")).pack(side="left")
        self.brain_state_lb = ttk.Label(top, text="● 大脑未运行", foreground="#888")
        self.brain_state_lb.pack(side="left", padx=16)
        self._brain_tip = _Tooltip(self.brain_state_lb)
        ttk.Button(top, text="启动 QQAI", command=self.start_all).pack(side="right", padx=4)
        ttk.Button(top, text="关闭 QQAI", command=self.stop_all).pack(side="right", padx=4)
        ttk.Button(top, text="重启大脑", command=self.restart_brain).pack(side="right", padx=4)
        ttk.Button(top, text="刷新状态", command=self.refresh_status).pack(side="right", padx=4)

        main = ttk.Panedwindow(self, orient="horizontal")
        main.pack(fill="both", expand=True, padx=10, pady=(0, 8))

        # 左：状态
        left = ttk.Frame(main)
        right = ttk.Frame(main)
        main.add(left, weight=1)
        main.add(right, weight=2)

        st = ttk.LabelFrame(left, text=" 全链路状态 ")
        st.pack(fill="x", padx=4, pady=4)
        self.status_vars = {}
        rows = [
            ("QQ 客户端", "qq"),
            ("NapCat 注入", "napcat"),
            ("Bridge 桥接", "bridge"),
            ("3002 监听", "p3002"),
            ("6099 WebUI", "p6099"),
            ("大脑 brain.py", "brain"),
        ]
        for i, (label, key) in enumerate(rows):
            ttk.Label(st, text=label).grid(row=i, column=0, sticky="w", padx=10, pady=3)
            var = tk.StringVar(value="检测中")
            self.status_vars[key] = var
            ttk.Label(st, textvariable=var, width=12).grid(row=i, column=1, sticky="w")
        ttk.Button(st, text="刷新", command=self.refresh_status).grid(row=len(rows), column=0, columnspan=2, pady=6)

        boot = ttk.LabelFrame(left, text=" 开机自启 & 关机钩子 ")
        boot.pack(fill="x", padx=4, pady=4)
        self.autostart_var = tk.BooleanVar()
        self.hook_var = tk.BooleanVar()
        ttk.Checkbutton(boot, text="开机自启（登录后自动拉起 QQAI）", variable=self.autostart_var,
                        command=self._toggle_autostart).grid(row=0, column=0, sticky="w", padx=10, pady=4)
        ttk.Checkbutton(boot, text="关机前自动优雅停止（防登录态丢失）", variable=self.hook_var,
                        command=self._toggle_shutdown_hook).grid(row=1, column=0, sticky="w", padx=10, pady=4)
        ttk.Label(boot, text="打勾立即生效；取消即关闭", foreground="#888").grid(row=2, column=0, sticky="w", padx=10, pady=(0, 4))


        ctrl = ttk.LabelFrame(left, text=" 全链路测试 ")
        ctrl.pack(fill="both", expand=True, padx=4, pady=4)
        ttk.Label(ctrl, text="模拟联系人发消息(不经过真实QQ)：").pack(anchor="w", padx=8, pady=(6, 2))
        _qq_pairs = _gui_qq_pairs()
        self.test_from = ttk.Combobox(ctrl, values=_qq_pairs, width=22)
        if _qq_pairs:
            self.test_from.set(_qq_pairs[0])
        self.test_from.pack(anchor="w", padx=8, pady=2)
        self.test_msg = tk.Text(ctrl, height=4)
        self.test_msg.pack(fill="x", padx=8, pady=4)
        self.test_msg.insert("1.0", "在吗？测试一下新大脑")
        ttk.Button(ctrl, text="发消息测试", command=self.run_test).pack(anchor="w", padx=8, pady=2)
        self.test_out = tk.Text(ctrl, height=8, state="disabled", bg="#f5f5f5")
        self.test_out.pack(fill="both", expand=True, padx=8, pady=(6, 8))

        # 右：Notebook
        nb = ttk.Notebook(right)
        nb.pack(fill="both", expand=True)
        self.tab_main = ttk.Frame(nb)
        self.tab_prov = ttk.Frame(nb)
        self.tab_pers = ttk.Frame(nb)
        self.tab_mem = ttk.Frame(nb)
        self.tab_log = ttk.Frame(nb)
        nb.add(self.tab_main, text=" 主配置 ")
        nb.add(self.tab_prov, text=" API 插件 ")
        nb.add(self.tab_pers, text=" 人格插件 ")
        nb.add(self.tab_mem, text=" 记忆模块 ")
        nb.add(self.tab_log, text=" 日志 ")

        self._build_main_tab()
        self._build_prov_tab()
        self._build_pers_tab()
        self._build_mem_tab()
        self._build_log_tab()

    def _build_main_tab(self):
        f = self.tab_main
        box = ttk.LabelFrame(f, text=" 大脑主配置 (brain_config.json) ")
        box.pack(fill="both", expand=True, padx=10, pady=10)
        self.cfg_provider_var = tk.StringVar()
        self.cfg_persona_var = tk.StringVar()
        self.cfg_poll_var = tk.StringVar()
        self.cfg_tail_var = tk.StringVar()
        grid = [
            ("API 插件 provider", self.cfg_provider_var, ["deepseek", "zhipu", "lmstudio"]),
            ("人格插件 persona", self.cfg_persona_var, _persona_key_options()),
            ("空闲轮询间隔(秒)", self.cfg_poll_var, None),
            ("上下文历史条数", self.cfg_tail_var, None),
        ]
        for i, (label, var, _) in enumerate(grid):
            ttk.Label(box, text=label).grid(row=i, column=0, sticky="e", padx=10, pady=8)
            ent = ttk.Entry(box, textvariable=var, width=28)
            ent.grid(row=i, column=1, sticky="w", padx=6)
        # --- 主动消息(proactive) 全部参数 (保存后点右上「重启大脑」生效) ---
        ttk.Separator(box, orient="horizontal").grid(row=len(grid), column=0, columnspan=4, sticky="we", padx=10, pady=6)
        self.pro_on_var = tk.BooleanVar()
        ttk.Checkbutton(box, text="启用主动消息（你久未说话时她主动找 ta 聊）", variable=self.pro_on_var).grid(
            row=len(grid) + 1, column=0, columnspan=4, sticky="w", padx=12, pady=4)
        self.pro_max_var = tk.StringVar()
        self.pro_idle_var = tk.StringVar()
        self.pro_gap_var = tk.StringVar()
        self.pro_chance_var = tk.StringVar()
        self.pro_wstart_var = tk.StringVar()
        self.pro_wend_var = tk.StringVar()
        self.pro_check_var = tk.StringVar()
        self.pro_targets_var = tk.StringVar()

        def _param(row, col, label, var, w=8):
            ttk.Label(box, text=label).grid(row=row, column=col, sticky="e", padx=(10, 4), pady=4)
            ttk.Entry(box, textvariable=var, width=w).grid(row=row, column=col + 1, sticky="w", padx=(0, 10), pady=4)

        _param(len(grid) + 2, 0, "每日上限(次)", self.pro_max_var)
        _param(len(grid) + 2, 2, "空闲多久才主动(分)", self.pro_idle_var)
        _param(len(grid) + 3, 0, "两次主动最小间隔(分)", self.pro_gap_var)
        _param(len(grid) + 3, 2, "触发机率 0~1", self.pro_chance_var)
        _param(len(grid) + 4, 0, "时间窗起(如 09:00)", self.pro_wstart_var)
        _param(len(grid) + 4, 2, "时间窗止(如 23:00)", self.pro_wend_var)
        _param(len(grid) + 5, 0, "心跳检查(秒)", self.pro_check_var)
        _param(len(grid) + 5, 2, "目标QQ(逗号分隔)", self.pro_targets_var, 22)
        ttk.Button(box, text="保存主配置", command=self.save_main_cfg).grid(row=len(grid) + 6, column=0, columnspan=4, pady=10)
        tip = ("说明：\n"
               "· provider 决定用哪个 API；persona 决定加载哪个人格库\n"
               "· 保存后点右上「重启大脑」立即生效；正在运行时会先写文件\n"
               "· 触发机率=闸门(时间窗/空闲/间隔/日限)全过后真发的概率，0.35 ≈ 平均三五次心跳里发一次，调小更安静\n"
               "· 目标QQ 填数字 id，逗号分隔")
        ttk.Label(box, text=tip, foreground="#666").grid(row=len(grid) + 7, column=0, columnspan=4, sticky="w", padx=10)


    def _build_prov_tab(self):
        f = self.tab_prov
        bar = ttk.Frame(f)
        bar.pack(fill="x", padx=10, pady=8)
        ttk.Label(bar, text="选择 API 插件：").pack(side="left")
        self.prov_list_var = tk.StringVar()
        self.prov_combo = ttk.Combobox(bar, textvariable=self.prov_list_var, state="readonly", width=18)
        self.prov_combo.pack(side="left", padx=6)
        ttk.Button(bar, text="加载", command=self.load_prov_edit).pack(side="left", padx=4)
        ttk.Button(bar, text="新建(复制模板)", command=self.new_prov).pack(side="left", padx=4)
        ttk.Button(bar, text="删除插件", command=self.del_prov).pack(side="left", padx=4)

        self.prov_ed = ttk.LabelFrame(f, text=" 插件参数 ")
        self.prov_ed.pack(fill="both", expand=True, padx=10, pady=(0, 8))
        self.prov_fields = {}
        fields = [
            ("name", "插件名(文件名)"), ("label", "显示名"),
            ("base_url", "API 地址"), ("api_key", "API Key(留空用环境变量)"),
            ("api_key_env", "环境变量名"), ("model", "模型名(留空自动)"),
            ("temperature", "温度"), ("max_tokens", "最大token"),
            ("json_mode", "JSON模式 true/false"), ("notes", "备注"),
        ]
        for i, (key, label) in enumerate(fields):
            ttk.Label(self.prov_ed, text=label).grid(row=i, column=0, sticky="e", padx=10, pady=4)
            var = tk.StringVar()
            ent = ttk.Entry(self.prov_ed, textvariable=var, width=52)
            ent.grid(row=i, column=1, sticky="we", padx=6, pady=4)
            self.prov_fields[key] = var
        self.prov_ed.columnconfigure(1, weight=1)
        btns = ttk.Frame(self.prov_ed)
        btns.grid(row=len(fields), column=0, columnspan=2, pady=8)
        ttk.Button(btns, text="保存插件", command=self.save_prov).pack(side="left", padx=8)
        ttk.Button(btns, text="测试此 API", command=self.test_prov).pack(side="left", padx=8)
        self.prov_test_out = ttk.Label(self.prov_ed, text="", foreground="#666", wraplength=800)
        self.prov_test_out.grid(row=len(fields) + 1, column=0, columnspan=2, padx=10, sticky="w")

    def _build_pers_tab(self):
        f = self.tab_pers
        bar = ttk.Frame(f)
        bar.pack(fill="x", padx=10, pady=8)
        ttk.Label(bar, text="选择人格插件：").pack(side="left")
        self.pers_list_var = tk.StringVar()
        self.pers_combo = ttk.Combobox(bar, textvariable=self.pers_list_var, state="readonly", width=18)
        self.pers_combo.pack(side="left", padx=6)
        ttk.Button(bar, text="加载", command=self.load_pers_view).pack(side="left", padx=4)
        ttk.Button(bar, text="新建人格", command=self.new_pers).pack(side="left", padx=4)

        self.pers_view = ttk.LabelFrame(f, text=" 人格详情 ")
        self.pers_view.pack(fill="both", expand=True, padx=10, pady=(0, 8))
        self.pers_text = tk.Text(self.pers_view, height=16, state="disabled")
        self.pers_text.pack(fill="both", expand=True, padx=8, pady=8)

    def _build_mem_tab(self):
        f = self.tab_mem
        box = ttk.LabelFrame(f, text=" 记忆模块 (brain_config.json → memory) ")
        box.pack(fill="both", expand=True, padx=10, pady=10)
        self.mem_on = tk.BooleanVar()
        self.mem_archive = tk.StringVar()
        self.mem_memfile = tk.StringVar()
        self.mem_msgs = tk.StringVar()
        self.mem_hours = tk.StringVar()
        self.mem_nickmap = tk.StringVar()
        ttk.Checkbutton(box, text="启用记忆模块", variable=self.mem_on).grid(row=0, column=0, columnspan=2, sticky="w", padx=10, pady=6)
        rows = [
            ("存档文件(archive_file)", self.mem_archive, 40),
            ("记忆沉淀文件(memory_file)", self.mem_memfile, 40),
            ("触发条数(trigger_msgs)", self.mem_msgs, 10),
            ("触发小时(trigger_hours)", self.mem_hours, 10),
        ]
        for i, (label, var, w) in enumerate(rows, start=1):
            ttk.Label(box, text=label).grid(row=i, column=0, sticky="e", padx=10, pady=4)
            ttk.Entry(box, textvariable=var, width=w).grid(row=i, column=1, sticky="w", padx=6)
        ttk.Label(box, text="昵称映射 nickname_map (JSON 行, 例: {\"123456\": \"昵称\"})").grid(row=len(rows) + 1, column=0, sticky="ne", padx=10, pady=4)
        self.mem_nick_txt = tk.Text(box, height=3, width=46)
        self.mem_nick_txt.grid(row=len(rows) + 1, column=1, sticky="w", padx=6, pady=4)
        ttk.Button(box, text="保存记忆配置", command=self.save_mem_cfg).grid(row=len(rows) + 2, column=0, columnspan=2, pady=10)

    def _build_log_tab(self):
        f = self.tab_log
        bar = ttk.Frame(f)
        bar.pack(fill="x", padx=10, pady=8)
        ttk.Label(bar, text="查看：").pack(side="left")
        self.log_src = ttk.Combobox(bar, values=["bridge.log", "brain.log(大脑)", "NapCat 最新日志", "回复请求/响应文件"], state="readonly", width=22)
        self.log_src.set("bridge.log")
        self.log_src.pack(side="left", padx=6)
        ttk.Button(bar, text="刷新", command=self.load_log).pack(side="left", padx=4)
        ttk.Button(bar, text="打开所在目录", command=self.open_log_dir).pack(side="left", padx=4)
        self.log_text = tk.Text(f, height=20, state="disabled")
        self.log_text.pack(fill="both", expand=True, padx=10, pady=(0, 10))

    # ---------- 配置加载 ----------
    def load_all_config(self):
        cfg = read_json(CFG_PATH, {})
        provs = sorted(p.stem for p in PROV_DIR.glob("*.json"))
        pers = sorted(p.stem for p in PERS_DIR.glob("*.json"))
        self._prov_names = provs
        self._pers_names = pers

        self.cfg_provider_var.set(cfg.get("provider", ""))
        self.cfg_persona_var.set(cfg.get("persona", ""))
        self.cfg_poll_var.set(str(cfg.get("poll_interval_idle", 2.0)))
        self.cfg_tail_var.set(str(cfg.get("history_tail", 40)))

        self.prov_combo["values"] = provs
        self.pers_combo["values"] = pers
        if cfg.get("provider") in provs:
            self.prov_combo.set(cfg["provider"])
        if cfg.get("persona") in pers:
            self.pers_combo.set(cfg["persona"])

        mem = cfg.get("memory", {})
        self.mem_on.set(bool(mem.get("enabled", True)))
        self.mem_archive.set(str(mem.get("archive_file", "")))
        self.mem_memfile.set(str(mem.get("memory_file", "")))
        self.mem_msgs.set(str(mem.get("trigger_msgs", 20)))
        self.mem_hours.set(str(mem.get("trigger_hours", 6)))

        pro = cfg.get("proactive", {}) or {}
        self.pro_on_var.set(bool(pro.get("enabled", False)))
        self.pro_max_var.set(str(pro.get("max_per_day", 5)))
        self.pro_idle_var.set(str(pro.get("min_idle_minutes", 15)))
        self.pro_gap_var.set(str(pro.get("min_gap_minutes", 40)))
        self.pro_chance_var.set(str(pro.get("chance", 1.0)))
        self.pro_wstart_var.set(str(pro.get("window_start", "09:00")))
        self.pro_wend_var.set(str(pro.get("window_end", "23:00")))
        self.pro_check_var.set(str(pro.get("check_interval_seconds", 30)))
        self.pro_targets_var.set(", ".join(str(x) for x in (pro.get("targets") or [])))

        nm = mem.get("nickname_map", {})
        try:
            self.mem_nick_txt.delete("1.0", "end")
            self.mem_nick_txt.insert("1.0", json.dumps(nm, ensure_ascii=False))
        except Exception:
            pass
        self._last_cfg = cfg

    # ---------- 状态 ----------
    def refresh_status(self):
        def work():
            procs = ps_query()
            qq = any(p.get("Name") == "QQ.exe" for p in procs)
            napcat = any(p.get("Name") == "NapCatWinBootMain.exe" for p in procs)
            bridge = any(p.get("Name") in ("pythonw.exe", "python.exe") and "qq_bridge_v2.py" in (p.get("CommandLine") or "") for p in procs)
            brain = any(p.get("Name") in ("pythonw.exe", "python.exe") and "brain.py" in (p.get("CommandLine") or "") for p in procs)
            p3002 = netstat_listen(3002)
            p6099 = netstat_listen(6099)
            self._set_status({"qq": qq, "napcat": napcat, "bridge": bridge,
                              "p3002": p3002, "p6099": p6099, "brain": brain})

        threading.Thread(target=work, daemon=True).start()

    def _set_status(self, st):
        def mark(key, ok, text=None):
            v = self.status_vars[key]
            if ok:
                v.set("● 运行中" if text is None else text)
            else:
                v.set("○ 未运行" if text is None else text)
        self.after(0, lambda: (mark("qq", st["qq"]), mark("napcat", st["napcat"]),
                               mark("bridge", st["bridge"]), mark("p3002", st["p3002"]),
                               mark("p6099", st["p6099"]), mark("brain", st["brain"]),
                               self._sync_brain_state(st["brain"])))

    def _sync_brain_state(self, running):
        warn_count, warns = 0, []
        try:
            hs = read_json(BASE / "memories" / "health_status.json")
            if isinstance(hs, dict):
                warn_count = int(hs.get("warn_count") or 0)
                warns = hs.get("warns") or []
                if not isinstance(warns, list):
                    warns = []
        except Exception:
            warn_count, warns = 0, []
        text, fg = _compose_brain_state(running, warn_count)
        self.brain_state_lb.config(text=text, foreground=fg)
        self._brain_tip.set("\n".join(str(w) for w in warns[:6]))

    def _auto_refresh(self):
        try:
            self.refresh_status()
        finally:
            self.after_id = self.after(5000, self._auto_refresh)

    # ---------- 开机自启 & 关机钩子 ----------
    AUTOSTART_VBS = Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "QQAI_watchdog.vbs"
    SHUTDOWN_BAT = ROOT / "companion-ui" / "tools" / "runtime" / "shutdown_hook.bat"
    WATCHDOG_PS1 = ROOT / "companion-ui" / "tools" / "runtime" / "watchdog.ps1"
    SHUTDOWN_TASK = "QQAI_ShutdownHook"

    def _run_rc(self, args):
        try:
            r = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="ignore",
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=15)
            return r.returncode, (r.stdout + r.stderr)
        except Exception as e:
            return -1, str(e)

    def _refresh_boot_options(self):
        """检测当前自启/钩子状态(启动时与切换后刷新 Checkbutton)"""
        try:
            self.autostart_var.set(self.AUTOSTART_VBS.exists())
        except Exception:
            pass
        try:
            rc, _ = self._run_rc(["schtasks", "/Query", "/TN", self.SHUTDOWN_TASK])
            self.hook_var.set(rc == 0)
        except Exception:
            self.hook_var.set(False)

    def _toggle_autostart(self):
        want = self.autostart_var.get()
        if want:
            if not messagebox.askyesno("开机自启", "开启后：登录 Windows 自动启动 QQAI 守护(watchdog)，\n自动拉起 QQ/NapCat/Bridge/大脑。\n\n确定开启？"):
                self.autostart_var.set(False)
                return
            try:
                self.AUTOSTART_VBS.parent.mkdir(parents=True, exist_ok=True)
                vbs = ("' QQAI autostart: hidden watchdog launcher (managed by QQAI GUI)\r\n"
                       "Set ws = CreateObject(\"Wscript.Shell\")\r\n"
                       f"ws.Run \"powershell -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File \"\"{WATCHDOG_PS1}\"\"\", 0, False\r\n")
                self.AUTOSTART_VBS.write_text(vbs, encoding="utf-16")
                messagebox.showinfo("已开启", "开机自启已开启\n下次登录 Windows 自动拉起 QQAI")
            except Exception as e:
                messagebox.showerror("失败", f"创建自启失败：{e}")
                self.autostart_var.set(False)
        else:
            if not messagebox.askyesno("关闭自启", "关闭开机自启？"):
                self.autostart_var.set(True)
                return
            try:
                self.AUTOSTART_VBS.unlink(missing_ok=True)
                messagebox.showinfo("已关闭", "开机自启已关闭")
            except Exception as e:
                messagebox.showerror("失败", f"删除自启失败：{e}")
                self.autostart_var.set(True)

    def _toggle_shutdown_hook(self):
        want = self.hook_var.get()
        if want:
            if not messagebox.askyesno("关机钩子", "开启后：Windows 关机/重启前自动运行优雅停止脚本\n(先停 QQAI 再让系统关机，防 QQ 登录态丢失，约 1~2 秒)\n\n确定开启？"):
                self.hook_var.set(False)
                return
            if not self.SHUTDOWN_BAT.exists():
                messagebox.showerror("失败", f"找不到关机脚本：{self.SHUTDOWN_BAT}")
                self.hook_var.set(False)
                return
            rc, out = self._run_rc(["schtasks", "/Create", "/TN", self.SHUTDOWN_TASK,
                                    "/TR", f"cmd.exe /c {self.SHUTDOWN_BAT}",
                                    "/SC", "ONEVENT", "/EC", "System",
                                    "/MO", "*[System[(EventID=1074)]]", "/F"])
            if rc == 0:
                messagebox.showinfo("已开启", "关机钩子已开启\n每次关机/重启前自动优雅停止 QQAI")
            else:
                messagebox.showerror("失败", f"创建计划任务失败({rc})：\n{out[:200]}\n\n可能需要管理员权限：\n右键管理端 → 以管理员身份运行")
                self.hook_var.set(False)
        else:
            rc, out = self._run_rc(["schtasks", "/Delete", "/TN", self.SHUTDOWN_TASK, "/F"])
            if rc == 0:
                messagebox.showinfo("已关闭", "关机钩子已关闭")
            else:
                messagebox.showerror("失败", f"删除计划任务失败({rc})：\n{out[:200]}")
                self.hook_var.set(True)


    # ---------- 一键启动(全链路) ----------
    def start_all(self):
        """一键拉起全链路：QQ → NapCat → qq_bridge_v2 → brain.py → watchdog.ps1。

        直接复用 ..\\companion-ui\\start_bot.bat（随项目整体搬迁）—— 该脚本内部已按组件逐项判活
        (进程/端口探测)，不会重复拉起已在运行的组件。完成后自动刷新状态面板。
        """
        if getattr(self, "_starting_all", False):
            messagebox.showinfo("提示", "一键启动已在执行中，请稍候…")
            return
        chain = ROOT / "companion-ui" / "tools" / "runtime" / "start_qq_chain.py"
        if not chain.exists():
            messagebox.showerror("错误", f"找不到启动脚本：{chain}")
            return
        self._starting_all = True

        def worker():
            try:
                subprocess.run([str(PYW), str(chain)], cwd=str(chain.parent),
                               timeout=240,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except Exception:
                pass  # 超时/被中断不影响后续刷新
            finally:
                self._starting_all = False
                self.after(1000, self.refresh_status)

        threading.Thread(target=worker, daemon=True).start()
        messagebox.showinfo("启动 QQAI", "已发起 QQAI 启动（QQ → NapCat → Bridge → AI大脑 → 守护）。\n"
                                       "全链路拉起约需 20~30 秒，完成后状态面板将自动刷新。")

    # ---------- 关闭 QQAI(全链路停止) ----------
    def stop_all(self):
        """一键关闭整个 QQAI：守护(watchdog) → AI大脑 → Bridge → NapCat → QQ。

        直接调 ..\\companion-ui\\runtime\\stop_bot.ps1（随项目整体搬迁；PowerShell 按命令行匹配，先杀 watchdog 防拉回）。
        2026-09-06 起不再走 stop_bot.bat：旧版 wmic 解析失效杀不掉进程，
        新版 bat 是双击壳(带 pause)，GUI 无窗口调用会被 pause 挂住。
        """
        if getattr(self, "_stopping_all", False):
            messagebox.showinfo("提示", "关闭已在执行中，请稍候…")
            return
        ps1 = ROOT / "companion-ui" / "tools" / "runtime" / "stop_bot.ps1"
        if not ps1.exists():
            messagebox.showerror("错误", f"找不到关闭脚本：{ps1}\n请确认 stop_bot.ps1 存在。")
            return
        if not messagebox.askyesno("确认关闭", "将停止整个 QQAI：\n守护 + AI大脑 + Bridge + NapCat + QQ\n确定关闭？"):
            return
        self._stopping_all = True

        def worker():
            try:
                # 直接调 ps1（不经过 bat 壳，避免 pause 挂起）；pythonw 无继承 PYTHONUTF8 问题
                subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                                "-File", str(ps1)],
                               cwd=str(BASE.parent),
                               timeout=120,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except Exception:
                pass  # 超时/被中断不影响后续刷新
            finally:
                self._stopping_all = False
                self.after(1000, self.refresh_status)

        threading.Thread(target=worker, daemon=True).start()
        messagebox.showinfo("关闭 QQAI", "已发起 QQAI 关闭（守护 → AI大脑 → Bridge → NapCat → QQ）。\n"
                                       "全链路停止约需 5~10 秒，完成后状态面板将自动刷新。")

    # ---------- 重启大脑(单独, 不碰 QQ/NapCat/Bridge) ----------
    def restart_brain(self):
        """只重启 brain.py：切换插件/人格/记忆/主动参数后点这里立即生效。
        杀进程按命令行匹配 'brain.py'，不会误杀本 GUI(命令行是 api_brain_gui.pyw)。"""
        if not messagebox.askyesno("重启大脑", "将停止并重新启动 brain.py。\nQQ / NapCat / Bridge 不受影响。\n\n确认？"):
            return

        def work():
            try:
                ps = ("Get-CimInstance Win32_Process -Filter \"name='pythonw.exe'\" "
                      "| Where-Object { $_.CommandLine -like '*brain.py*' } "
                      "| ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }")
                run_cmd(["powershell", "-NoProfile", "-Command", ps])
                time.sleep(0.8)
                env = dict(os.environ)
                env.pop("PYTHONUTF8", None)      # 防子进程继承后 GBK 解码崩溃(与 bridge 同款坑)
                env.pop("PYTHONIOENCODING", None)
                subprocess.Popen([PYW, str(BASE / "brain.py")], cwd=str(BASE), env=env,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                time.sleep(2.5)
            finally:
                self.after(0, self.refresh_status)

        threading.Thread(target=work, daemon=True).start()
        messagebox.showinfo("重启大脑", "已发起重启，2~3 秒后状态面板自动刷新。")

    # ---------- 主配置保存 ----------
    def save_main_cfg(self):
        cfg = read_json(CFG_PATH, {}) or {}
        cfg["provider"] = self.cfg_provider_var.get().strip()
        cfg["persona"] = self.cfg_persona_var.get().strip()
        try:
            cfg["poll_interval_idle"] = float(self.cfg_poll_var.get())
        except ValueError:
            messagebox.showwarning("格式错误", "轮询间隔需为数字")
            return
        try:
            cfg["history_tail"] = int(self.cfg_tail_var.get())
        except ValueError:
            messagebox.showwarning("格式错误", "历史条数需为整数")
            return
        pro = cfg.get("proactive") or {}
        pro["enabled"] = bool(self.pro_on_var.get())
        try:
            pro["max_per_day"] = int(self.pro_max_var.get() or 5)
            pro["min_idle_minutes"] = int(self.pro_idle_var.get() or 15)
            pro["min_gap_minutes"] = int(self.pro_gap_var.get() or 40)
            ch = float(self.pro_chance_var.get() or 1.0)
            if not (0 < ch <= 1):
                messagebox.showwarning("格式错误", "触发机率需在 0~1 之间(如 0.35)")
                return
            pro["chance"] = ch
            pro["check_interval_seconds"] = float(self.pro_check_var.get() or 30)
        except ValueError:
            messagebox.showwarning("格式错误", "主动消息数字参数格式不对（机率 0~1 小数，其余整数）")
            return
        ws = self.pro_wstart_var.get().strip()
        we = self.pro_wend_var.get().strip()
        if not (ws and we and ":" in ws and ":" in we):
            messagebox.showwarning("格式错误", "时间窗格式如 09:00 / 23:00")
            return
        pro["window_start"] = ws
        pro["window_end"] = we
        tgt = [t.strip() for t in self.pro_targets_var.get().replace("，", ",").split(",") if t.strip()]
        if not tgt:
            messagebox.showwarning("格式错误", "目标QQ 至少填一个数字 id")
            return
        pro["targets"] = tgt
        cfg["proactive"] = pro

        write_json(CFG_PATH, cfg)
        messagebox.showinfo("已保存", "主配置已写入 brain_config.json\n（点「重启大脑」立即生效）")

    # ---------- Provider ----------
    def _prov_path(self, name):
        return PROV_DIR / f"{name}.json"

    def load_prov_edit(self):
        name = self.prov_list_var.get().strip()
        if not name:
            return
        p = read_json(self._prov_path(name))
        if not p:
            messagebox.showerror("读取失败", f"找不到 {name}.json")
            return
        self._editing_prov = name
        for k, var in self.prov_fields.items():
            val = p.get(k)
            if isinstance(val, bool):
                val = "true" if val else "false"
            elif isinstance(val, (int, float)):
                val = str(val)
            else:
                val = "" if val is None else str(val)
            var.set(val)
        self.prov_test_out.config(text="已加载。点「测试此 API」验证连通性。")

    def save_prov(self):
        name = getattr(self, "_editing_prov", None)
        if not name:
            messagebox.showwarning("提示", "先选择一个插件并点「加载」")
            return
        try:
            obj = {
                "name": self.prov_fields["name"].get().strip(),
                "label": self.prov_fields["label"].get().strip(),
                "type": "openai_compatible",
                "base_url": self.prov_fields["base_url"].get().strip(),
                "api_key": self.prov_fields["api_key"].get().strip(),
                "api_key_env": self.prov_fields["api_key_env"].get().strip(),
                "model": self.prov_fields["model"].get().strip(),
                "temperature": float(self.prov_fields["temperature"].get() or 0.9),
                "max_tokens": int(self.prov_fields["max_tokens"].get() or 600),
                "json_mode": self.prov_fields["json_mode"].get().strip().lower() in ("true", "1", "是"),
                "notes": self.prov_fields["notes"].get().strip(),
            }
        except ValueError:
            messagebox.showwarning("格式错误", "temperature/max_tokens/json_mode 格式不对")
            return
        new_name = obj["name"]
        if new_name != name:
            old = self._prov_path(name)
            write_json(self._prov_path(new_name), obj)
            old.unlink(missing_ok=True)
            # 改名的正是当前在用插件 → 同步 brain_config，避免大脑下次启动找不到 json 崩溃
            cfg = read_json(CFG_PATH, {}) or {}
            if cfg.get("provider") == name:
                cfg["provider"] = new_name
                write_json(CFG_PATH, cfg)
                messagebox.showinfo("已同步", f"当前使用的 provider 已自动改为 {new_name}（重启大脑后生效）")
        else:
            write_json(self._prov_path(name), obj)
        self.load_all_config()
        messagebox.showinfo("已保存", f"插件 {new_name}.json 已保存")

    def test_prov(self):
        name = getattr(self, "_editing_prov", None)
        if not name:
            messagebox.showwarning("提示", "先选择一个插件并点「加载」")
            return
        prov = read_json(self._prov_path(name))
        self.prov_test_out.config(text="测试中...")

        def work():
            sys.path.insert(0, str(BASE))
            try:
                import brain as B
                key = B.resolve_api_key(prov)
                if not key:
                    raise RuntimeError("未找到 API Key（api_key 为空且环境变量里没有同名变量）")
                msg = [{"role": "user", "content": "只回复两个字：你好"}]
                text = B.call_api(prov, msg, temperature=0.5, max_tokens=50)
                self.after(0, lambda: self.prov_test_out.config(
                    text=f"✅ 连通成功。模型回复：{text[:120]}", foreground="#2e7d32"))
            except Exception as e:
                self.after(0, lambda: self.prov_test_out.config(
                    text=f"❌ 测试失败：{e}", foreground="#c62828"))

        threading.Thread(target=work, daemon=True).start()

    def new_prov(self):
        name = tk.simpledialog.askstring("新建插件", "插件名（英文，如 myapi）：", parent=self)
        if not name:
            return
        if (PROV_DIR / f"{name}.json").exists():
            messagebox.showwarning("已存在", f"{name}.json 已存在")
            return
        tmpl = read_json(PROV_DIR / "_template.json", {})
        tmpl["name"] = name
        write_json(PROV_DIR / f"{name}.json", tmpl)
        self.load_all_config()
        self.prov_list_var.set(name)
        self.load_prov_edit()
        messagebox.showinfo("已创建", "已按模板创建，请填 base_url 与 key 后保存")

    def del_prov(self):
        name = self.prov_list_var.get().strip()
        if not name or name == "_template":
            return
        cfg = read_json(CFG_PATH, {}) or {}
        if cfg.get("provider") == name:
            messagebox.showwarning("正在使用", f"{name} 是当前 provider，不能删除。\n请先在「主配置」切换到其他插件。")
            return
        if not messagebox.askyesno("确认删除", f"删除插件 {name}.json？"):
            return
        try:
            (PROV_DIR / f"{name}.json").unlink()
            self.load_all_config()
            messagebox.showinfo("已删除", f"{name}.json 已删除")
        except Exception as e:
            messagebox.showerror("失败", str(e))

    # ---------- Persona ----------
    def _pers_path(self, name):
        return PERS_DIR / f"{name}.json"

    def load_pers_view(self):
        name = self.pers_list_var.get().strip()
        if not name:
            return
        p = read_json(self._pers_path(name))
        if not p:
            messagebox.showerror("读取失败", f"找不到 {name}.json")
            return
        txt = json.dumps(p, ensure_ascii=False, indent=2)
        self.pers_text.config(state="normal")
        self.pers_text.delete("1.0", "end")
        self.pers_text.insert("1.0", txt)
        self.pers_text.config(state="disabled")

    def new_pers(self):
        name = tk.simpledialog.askstring("新建人格", "人格名（如 张三）：", parent=self)
        if not name:
            return
        if (PERS_DIR / f"{name}.json").exists():
            messagebox.showwarning("已存在", f"{name}.json 已存在")
            return
        obj = {
            "name": name,
            "label": f"{name}（人格描述）",
            "dir": str(ROOT / "companion-ui" / "人格"),
            "files": ["设定.md"],
            "policy": "all",
            "identity_line": f"你是{name}。",
        }
        write_json(PERS_DIR / f"{name}.json", obj)
        self.load_all_config()
        self.pers_list_var.set(name)
        self.load_pers_view()
        messagebox.showinfo("已创建", "人格模板已创建，请编辑 json 指向正确的人格目录与文件")

    # ---------- 记忆 ----------
    def save_mem_cfg(self):
        cfg = read_json(CFG_PATH, {}) or {}
        mem = cfg.get("memory", {}) or {}
        mem["enabled"] = self.mem_on.get()
        mem["archive_file"] = self.mem_archive.get().strip()
        mem["memory_file"] = self.mem_memfile.get().strip()
        try:
            mem["trigger_msgs"] = int(self.mem_msgs.get())
            mem["trigger_hours"] = int(self.mem_hours.get())
        except ValueError:
            messagebox.showwarning("格式错误", "触发条数/小时需为整数")
            return
        try:
            mem["nickname_map"] = json.loads(self.mem_nick_txt.get("1.0", "end").strip() or "{}")
        except json.JSONDecodeError:
            messagebox.showwarning("格式错误", "昵称映射不是合法 JSON")
            return
        cfg["memory"] = mem
        write_json(CFG_PATH, cfg)
        self._last_cfg = cfg
        messagebox.showinfo("已保存", "记忆配置已写入")

    # ---------- 测试 ----------
    def run_test(self):
        """本地全链路模拟：回复写入独立临时目录，绝不写真实 bridge 目录。

        为什么必须隔离: 运行中的 bridge 每 0.5s 轮询 NapCat\\.reply_response.json，
        测试若直写真实目录 = 回复会真的发到对方 QQ 上，且与常驻 brain 双写互踩。
        """
        src = self.test_from.get()
        uid = src.split()[0] if src else "10000"
        msg = self.test_msg.get("1.0", "end").strip()
        if not msg:
            messagebox.showwarning("提示", "先输入测试消息")
            return
        self._append_test_out("▶ 本地模拟发送给 " + src + "（回复不经过真实 QQ）\n")
        cfg = read_json(CFG_PATH, {})
        prov = read_json(PROV_DIR / f"{cfg.get('provider','deepseek')}.json")
        pers = read_json(PERS_DIR / f"{cfg.get('persona','_example')}.json")

        def work():
            import tempfile
            sys.path.insert(0, str(BASE))
            try:
                import brain as B
                persona_system = B._apply_world_words(
                    B.load_persona_files(pers),   # 2026-12-04：STYLE_RULES 已拆成 rules 下各规则文件，不再单独拼接
                    B._load_world(), pers)  # 2026-10-21 R2a：人格正文已占位符化
                # 隔离: bridge_dir → 一次性临时目录; 历史仍读真实 jsonl(只读, 无副作用)
                test_dir = Path(tempfile.mkdtemp(prefix="qqai_test_"))
                test_cfg = dict(cfg)
                test_cfg["bridge_dir"] = str(test_dir)
                req = {
                    "user_id": int(uid),
                    "messages": [{"seq": "test0001", "message": msg, "ts": time.strftime("%Y-%m-%dT%H:%M:%S")}],
                    "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    "message_type": "private",
                    "batch": True,
                }
                B.handle_batch(req, test_cfg, prov, persona_system, persona=pers)
                resp_path = test_dir / ".reply_response.json"
                if resp_path.exists():
                    content = resp_path.read_text(encoding="utf-8")
                    self.after(0, lambda c=content: self._append_test_out("⇦ 模拟回复:\n" + c[:600] + "\n\n"))
                else:
                    self.after(0, lambda: self._append_test_out("⇦ 未生成响应文件，请看日志页 brain.log\n\n"))
            except Exception as e:
                self.after(0, lambda: self._append_test_out("❌ 测试异常: %s\n\n" % e))

        threading.Thread(target=work, daemon=True).start()

    def _append_test_out(self, s):
        self.test_out.config(state="normal")
        self.test_out.insert("end", s)
        self.test_out.see("end")
        self.test_out.config(state="disabled")

    # ---------- 日志 ----------
    def load_log(self):
        src = self.log_src.get()
        text = ""
        if src == "bridge.log":
            text = self._tail(NAPCAT_LOG, 80)
        elif src == "brain.log(大脑)":
            text = self._tail(BASE / "brain.log", 120)
        elif src == "NapCat 最新日志":
            logs = sorted(NAPCAT_DIR.glob("logs/*.log"), key=lambda p: p.stat().st_mtime, reverse=True)
            if logs:
                text = f"文件: {logs[0]}\n\n" + self._tail(logs[0], 120)
            else:
                text = "NapCat logs 目录无 .log 文件"
        elif src == "回复请求/响应文件":
            req = NAPCAT_DIR / ".reply_request.json"
            rsp = NAPCAT_DIR / ".reply_response.json"
            text = "--- .reply_request.json ---\n" + (req.read_text(encoding="utf-8") if req.exists() else "(无)") + \
                   "\n\n--- .reply_response.json ---\n" + (rsp.read_text(encoding="utf-8") if rsp.exists() else "(无)")
        self.log_text.config(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.insert("1.0", text or "(空)")
        self.log_text.config(state="disabled")

    def _tail(self, path, n):
        try:
            lines = Path(path).read_text(encoding="utf-8", errors="ignore").splitlines()
            return "\n".join(lines[-n:])
        except Exception:
            return "(无法读取)"

    def open_log_dir(self):
        src = self.log_src.get()
        d = NAPCAT_DIR if src != "brain.log(大脑)" else BASE
        os.startfile(str(d))


if __name__ == "__main__":
    app = App()
    app.mainloop()
