# -*- coding: utf-8 -*-
"""QQ 分身管理后台 v2 — 联系人管理"""
import json
import subprocess
import tkinter as tk
from tkinter import ttk, messagebox, simpledialog
from pathlib import Path

def _atomic_write_text(path, text, encoding="utf-8"):
    """原子写：先写同目录 .tmp 再替换 —— 防中断留半截文件（交办外补·2026-10-12）"""
    p = Path(path)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(text, encoding=encoding)
    tmp.replace(p)

BRIDGE_DIR = Path(__file__).resolve().parent.parent / "NapCat"
PYW = Path(__file__).resolve().parent.parent / "python311" / "pythonw.exe"
CONTACTS_FILE = BRIDGE_DIR / "contacts.json"


def _find_root():
    """向上找项目根：以 api_brain/brain.py 为标记。⛔ 不许写 parents[N]（目录深度会变）。"""
    here = Path(__file__).resolve().parent
    for p in [here, *here.parents]:
        if (p / "api_brain" / "brain.py").exists():
            return p
    return here.parent


ROOT = _find_root()
# ---- 2026-10-17 QQ链路双入口 S4：桥搬家后的路径修正 ----
# ⚠️ 本工具「一键启动」起的是 QQ → NapCat → Bridge，即【大号（NapCat）】那条线，
#    对应的桥是 NapCat\qq_bridge_napcat.py。
#    ⛔ 不能指向 qqbot\ 下那份官方桥（那是小号/官方线）：
#    两个桥共用 NapCat\.bridge.lock、都要 3002 ⇒ 起错就是抢端口 + 互相把对方踢下线。
NAPCAT_BRIDGE_SCRIPT = ROOT / "NapCat" / "qq_bridge_napcat.py"
BOT_BRIDGE_SCRIPT = ROOT / "companion-ui" / "tools" / "runtime" / "qqbot" / "qq_bridge_v2.py"   # 小号线（本工具不用）

# 开源解耦 W4：实例身份（QQ/昵称/人格清单）一律从配置动态读，不再硬编码。
def _persona_key_options():
    try:
        d = Path(__file__).resolve().parents[1] / "api_brain" / "personas"
        ks = sorted(p.stem for p in d.glob("*.json"))
        return ks or ["_example"]
    except Exception:
        return ["_example"]
GROUPS = ["兄弟", "表妹", "同学", "家人", "测试", "未知"]


def _qq_exe_path():
    """QQ 客户端路径：从注册表 UninstallString 推（⛔ 别写死，2026-10-16）。读不到才退回默认目录。"""
    try:
        r = subprocess.run(["reg", "query", r"HKLM\SOFTWARE\WOW6432Node\Microsoft\Windows"
                            r"\CurrentVersion\Uninstall\QQ", "/v", "UninstallString"],
                           capture_output=True, text=True, timeout=10)
        key = next((l for l in (r.stdout or "").splitlines() if "REG_SZ" in l), "")
        p = Path(key.split("REG_SZ", 1)[-1].strip().strip('"')).parent / "QQ.exe"
        if key and p.exists():
            return p
    except Exception:
        pass
    return Path(r"C:\Program Files\Tencent\QQNT\QQ.exe")

def get_all_groups(contacts):
    """从已有联系人和预设分组中合并去重"""
    from_contacts = {c.get("group", "") for c in contacts if c.get("group")}
    merged = list(dict.fromkeys(GROUPS + sorted(from_contacts - set(GROUPS))))
    return merged

ACCENT = "#3B82F6"
ACCENT_HOVER = "#2563EB"
DANGER = "#EF4444"
DANGER_HOVER = "#DC2626"
GREEN = "#22C55E"
BG = "#111111"
BG_WIDGET = "#1A1A1A"
BG_HEADER = "#0F0F1A"
BG_INPUT = "#262626"
FG = "#E4E4E4"
FG_DIM = "#9CA3AF"
FG_HEADER = "#60A5FA"


class ContactManager:
    def __init__(self, root):
        self.root = root
        self.root.title("QQ 分身管理后台")
        self.root.geometry("880x520")
        self.root.minsize(700, 400)
        self.root.configure(bg=BG)
        self.contacts = []

        self._setup_style()
        self._build_ui()
        self.refresh()

    def _setup_style(self):
        s = ttk.Style()
        s.theme_use("clam")

        s.configure(".", background=BG, foreground=FG, font=("Segoe UI", 11))
        s.configure("TButton", background=BG_WIDGET, foreground=FG, borderwidth=0,
                     focusthickness=0, padding=(12, 6))
        s.map("TButton", background=[("active", "#333333")])

        s.configure("Treeview", background=BG_WIDGET, foreground=FG,
                     fieldbackground=BG_WIDGET, borderwidth=0, rowheight=34)
        s.configure("Treeview.Heading", background="#181818", foreground=FG_HEADER,
                     font=("Segoe UI", 11, "bold"), borderwidth=0, relief="flat")
        s.map("Treeview.Heading", background=[("active", "#222222")])
        s.map("Treeview", background=[("selected", "#1E3A5F")],
              foreground=[("selected", "#FFFFFF")])

        s.configure("TScrollbar", background=BG, troughcolor=BG_WIDGET, borderwidth=0)
        s.map("TScrollbar", background=[("active", "#444444")])

        s.configure("Accent.TButton", background=ACCENT, foreground="#FFFFFF",
                     font=("Segoe UI", 11, "bold"), borderwidth=0, padding=(16, 7))
        s.map("Accent.TButton", background=[("active", ACCENT_HOVER)])

        s.configure("Danger.TButton", background=BG_WIDGET, foreground=DANGER,
                     font=("Segoe UI", 11, "bold"), borderwidth=1, padding=(16, 7))
        s.map("Danger.TButton", background=[("active", "#2A1515")])

        s.configure("Success.TButton", background=GREEN, foreground="#FFFFFF",
                     font=("Segoe UI", 11, "bold"), borderwidth=0, padding=(12, 7))
        s.map("Success.TButton", background=[("active", "#16A34A")])

        s.configure("Dark.TButton", foreground=FG, font=("Segoe UI", 11),
                     borderwidth=0, padding=(12, 7))
        s.map("Dark.TButton", background=[("active", "#333333")])

    # ---- UI ----

    def _build_ui(self):
        # 标题栏
        header = tk.Frame(self.root, bg=BG_HEADER, height=52)
        header.pack(fill=tk.X)
        header.pack_propagate(False)
        tk.Label(header, text="QQ 分身管理后台", font=("Segoe UI", 16, "bold"),
                 fg=FG_HEADER, bg=BG_HEADER).pack(side=tk.LEFT, padx=20, pady=10)
        tk.Label(header, text="联系人 · 白名单", font=("Segoe UI", 10),
                 fg=FG_DIM, bg=BG_HEADER).pack(side=tk.LEFT, padx=4, pady=10)

        # 工具栏
        bar = tk.Frame(self.root, bg=BG)
        bar.pack(fill=tk.X, padx=12, pady=(10, 0))

        ttk.Button(bar, text="＋  添加", style="Accent.TButton",
                   command=self.add_contact).pack(side=tk.LEFT, padx=3)
        ttk.Button(bar, text="✕  删除", style="Danger.TButton",
                   command=self.delete_contact).pack(side=tk.LEFT, padx=3)
        ttk.Button(bar, text="保存", style="Success.TButton",
                   command=self.save).pack(side=tk.LEFT, padx=3)

        tk.Frame(bar, bg="#333333", width=1, height=26).pack(side=tk.LEFT, padx=10, pady=2)
        ttk.Button(bar, text="刷新", style="Dark.TButton",
                   command=self.refresh).pack(side=tk.LEFT, padx=3)

        tk.Frame(bar, bg="#333333", width=1, height=26).pack(side=tk.LEFT, padx=10, pady=2)
        ttk.Button(bar, text="▶  启动依赖", style="Dark.TButton",
                   command=self.start_all).pack(side=tk.LEFT, padx=3)
        ttk.Button(bar, text="■  停止依赖", style="Danger.TButton",
                   command=self.stop_bridge).pack(side=tk.LEFT, padx=3)

        # 表格
        tf = tk.Frame(self.root, bg=BG_WIDGET, highlightthickness=0)
        tf.pack(fill=tk.BOTH, expand=True, padx=12, pady=(8, 0))

        cols = ("wl", "uid", "name", "nickname", "group", "chat_file")
        self.tree = ttk.Treeview(tf, columns=cols, show="headings", selectmode="browse")

        self.tree.heading("wl", text="白名单")
        self.tree.heading("uid", text="UID")
        self.tree.heading("name", text="名字")
        self.tree.heading("nickname", text="昵称")
        self.tree.heading("group", text="分组")
        self.tree.heading("chat_file", text="聊天文件")

        self.tree.column("wl", width=56, anchor="center", stretch=False)
        self.tree.column("uid", width=120, anchor="center")
        self.tree.column("name", width=110)
        self.tree.column("nickname", width=110)
        self.tree.column("group", width=90, anchor="center")
        self.tree.column("chat_file", width=250)

        sb = ttk.Scrollbar(tf, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(6, 0), pady=6)
        sb.pack(side=tk.RIGHT, fill=tk.Y, pady=6, padx=(0, 4))

        self.tree.bind("<Double-1>", self._on_dblclick)
        self.tree.bind("<ButtonRelease-1>", self._on_click)

        # 状态栏
        footer = tk.Frame(self.root, bg=BG, height=28)
        footer.pack(fill=tk.X, side=tk.BOTTOM)
        footer.pack_propagate(False)
        self.status = tk.Label(footer, text="", font=("Segoe UI", 9),
                               fg=FG_DIM, bg=BG, anchor="w")
        self.status.pack(side=tk.LEFT, padx=16, pady=3)
        tk.Label(footer, text="双击编辑  ·  点击白名单列切换  ·  保存后立即生效",
                 font=("Segoe UI", 9), fg="#444444", bg=BG).pack(
            side=tk.RIGHT, padx=16, pady=3)

    # ---- 数据 ----

    def load(self):
        try:
            self.contacts = json.loads(CONTACTS_FILE.read_text(encoding="utf-8-sig"))
        except Exception:
            self.contacts = []

    def refresh(self):
        self.load()
        self._render()
        self.status.config(text=f"共 {len(self.contacts)} 个联系人")

    def _render(self):
        for row in self.tree.get_children():
            self.tree.delete(row)
        for c in sorted(self.contacts, key=lambda x: x.get("uid", 0)):
            wl = c.get("whitelist", False)
            tag = "on" if wl else "off"
            self.tree.insert("", tk.END, values=(
                "●" if wl else "○",
                c.get("uid"),
                c.get("name", ""),
                c.get("nickname", ""),
                c.get("group", ""),
                c.get("chat_file", ""),
            ), tags=(tag,))
        self.tree.tag_configure("on", foreground=GREEN)
        self.tree.tag_configure("off", foreground="#555555")

    # ---- 交互 ----

    def _on_click(self, event):
        region = self.tree.identify_region(event.x, event.y)
        col = int(self.tree.identify_column(event.x)[1:]) - 1
        item = self.tree.identify_row(event.y)
        if region == "cell" and item and col == 0:
            self._toggle_wl(item)

    def _toggle_wl(self, item):
        uid = int(self.tree.item(item, "values")[1])
        for c in self.contacts:
            if c["uid"] == uid:
                c["whitelist"] = not c.get("whitelist", False)
                break
        self._render()
        self.status.config(text="白名单已更新  —  点击「保存」立即生效")

    def _on_dblclick(self, event):
        item = self.tree.identify_row(event.y)
        col = int(self.tree.identify_column(event.x)[1:]) - 1
        if not item or col == 0:
            return
        uid = int(self.tree.item(item, "values")[1])
        field_names = ("wl", "uid", "name", "nickname", "group", "chat_file")
        field = field_names[col]
        cur_val = self.tree.item(item, "values")[col]

        if field == "uid":
            messagebox.showwarning("提示", "UID 不可直接修改，请删除后重新添加")
            return

        if field == "group":
            result = self._combo_dialog(cur_val)
        else:
            result = simpledialog.askstring("编辑", f"{field}：", initialvalue=cur_val, parent=self.root)

        if result is not None:
            for c in self.contacts:
                if c["uid"] == uid:
                    c[field] = result
                    break
            self._render()
            self.status.config(text="已修改  —  点击「保存」立即生效")

    def _combo_dialog(self, current):
        dlg = tk.Toplevel(self.root)
        dlg.title("选择分组")
        dlg.geometry("220x110")
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.configure(bg=BG_WIDGET)
        dlg.resizable(False, False)

        var = tk.StringVar(value=current or "")
        all_groups = get_all_groups(self.contacts)
        cb = ttk.Combobox(dlg, textvariable=var, values=all_groups,
                          font=("Segoe UI", 11))
        cb.pack(padx=20, pady=(16, 12))

        bf = tk.Frame(dlg, bg=BG_WIDGET)
        bf.pack()
        tk.Button(bf, text="确定", font=("Segoe UI", 10, "bold"), bg=ACCENT, fg="white",
                  relief="flat", padx=16, pady=2,
                  command=lambda: (setattr(dlg, "_choice", var.get()), dlg.destroy())).pack(side=tk.LEFT, padx=6)
        tk.Button(bf, text="取消", font=("Segoe UI", 10), bg="#333333", fg=FG,
                  relief="flat", padx=16, pady=2,
                  command=dlg.destroy).pack(side=tk.LEFT, padx=6)

        dlg._choice = None
        self.root.wait_window(dlg)
        return dlg._choice

    # ---- 增删 ----

    def add_contact(self):
        dlg = tk.Toplevel(self.root)
        dlg.title("添加联系人")
        dlg.geometry("340x310")
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.configure(bg=BG_WIDGET)
        dlg.resizable(False, False)

        entries = {}
        for i, (label, key) in enumerate([("UID *", "uid"), ("名字", "name"), ("昵称", "nickname")]):
            tk.Label(dlg, text=label, font=("Segoe UI", 10), fg=FG_DIM, bg=BG_WIDGET).pack(
                padx=28, pady=(12 if i == 0 else 4, 0), anchor="w")
            e = tk.Entry(dlg, font=("Segoe UI", 12), bg=BG_INPUT, fg=FG,
                         insertbackground=FG, relief="flat", bd=5)
            e.pack(padx=28, fill=tk.X, pady=2)
            entries[key] = e

        tk.Label(dlg, text="分组", font=("Segoe UI", 10), fg=FG_DIM, bg=BG_WIDGET).pack(
            padx=28, pady=(8, 0), anchor="w")
        grp_var = tk.StringVar(value="未知")
        all_groups = get_all_groups(self.contacts)
        ttk.Combobox(dlg, textvariable=grp_var, values=all_groups,
                     font=("Segoe UI", 11)).pack(padx=28, fill=tk.X, pady=2)

        result = [None]

        def ok():
            uid_str = entries["uid"].get().strip()
            if not uid_str:
                messagebox.showwarning("提示", "UID 为必填", parent=dlg)
                return
            try:
                uid = int(uid_str)
            except ValueError:
                messagebox.showerror("错误", "UID 必须是数字", parent=dlg)
                return
            if any(c["uid"] == uid for c in self.contacts):
                messagebox.showwarning("提示", f"UID {uid} 已存在", parent=dlg)
                return
            nick = entries["nickname"].get().strip()
            result[0] = {
                "uid": uid, "name": entries["name"].get().strip(),
                "nickname": nick,
                "group": grp_var.get(), "chat_file": f"{uid}_{nick}.txt", "whitelist": True,
            }
            dlg.destroy()

        bf = tk.Frame(dlg, bg=BG_WIDGET)
        bf.pack(pady=16)
        tk.Button(bf, text="添加", font=("Segoe UI", 11, "bold"), bg=ACCENT, fg="white",
                  relief="flat", padx=20, pady=3, command=ok).pack(side=tk.LEFT, padx=8)
        tk.Button(bf, text="取消", font=("Segoe UI", 11), bg="#333333", fg=FG,
                  relief="flat", padx=20, pady=3, command=dlg.destroy).pack(side=tk.LEFT, padx=8)

        self.root.wait_window(dlg)
        if result[0]:
            self.contacts.append(result[0])
            self._render()
            self.status.config(text=f"已添加 {result[0]['nickname'] or result[0]['uid']}  —  点击「保存」立即生效")

    def delete_contact(self):
        sel = self.tree.selection()
        if not sel:
            messagebox.showinfo("提示", "请先选中一行")
            return
        uid = int(self.tree.item(sel[0], "values")[1])
        name = self.tree.item(sel[0], "values")[3] or str(uid)
        if not messagebox.askyesno("确认", f"删除联系人「{name}」？"):
            return
        self.contacts = [c for c in self.contacts if c["uid"] != uid]
        self._render()
        self.status.config(text=f"已删除 {name}  —  点击「保存」立即生效")

    def save(self):
        try:
            _atomic_write_text(CONTACTS_FILE, json.dumps(self.contacts, ensure_ascii=False, indent=2))
            self.status.config(text="已保存到 contacts.json")
        except Exception as e:
            messagebox.showerror("保存失败", str(e))

    def stop_bridge(self):
        """停止 Bridge 和 NapCat 进程"""
        self.status.config(text="正在停止 Bridge 和 NapCat...")
        try:
            # 杀 Bridge
            subprocess.run(
                ['powershell', '-Command',
                 'Get-CimInstance Win32_Process -Filter "CommandLine LIKE \'%qq_bridge_napcat%\' AND ProcessId <> $PID" | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }'],
                capture_output=True, timeout=8,
                creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0)
            # 杀 NapCat（node 进程包含 napcat 命令行关键字）
            subprocess.run(
                ['powershell', '-Command',
                 'Get-CimInstance Win32_Process -Filter "(CommandLine LIKE \'%napcat%\' OR CommandLine LIKE \'%NapCat%\') AND ProcessId <> $PID" | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }'],
                capture_output=True, timeout=8,
                creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0)
            # 杀 watchdog（否则守护进程会立刻把依赖拉回来）
            subprocess.run(
                ['powershell', '-Command',
                 'Get-CimInstance Win32_Process -Filter "CommandLine LIKE \'%watchdog.ps1%\' AND ProcessId <> $PID" | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }'],
                capture_output=True, timeout=8,
                creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0)
            # 确认 3002 端口已释放
            if not self._port_listening(3002):
                self.status.config(text="依赖已停止")
            else:
                self.status.config(text="进程已杀但 3002 端口仍占用，请手动检查")
        except Exception as e:
            self.status.config(text=f"停止异常: {e}")

    def start_all(self):
        """一键启动全部依赖：QQ → NapCat → Bridge"""
        bridge_script = NAPCAT_BRIDGE_SCRIPT
        napcat_bat = BRIDGE_DIR / "launcher-user.bat"
        if not bridge_script.exists():
            messagebox.showerror("错误", f"找不到 {bridge_script}")
            return

        self.status.config(text="正在清理旧 Bridge 进程...")
        self._kill_bridge()

        self.status.config(text="[1/3] 检查 QQ...")
        if not self._process_alive("QQ"):
            subprocess.Popen('start "" "%s"' % _qq_exe_path(), shell=True)
            self.status.config(text="QQ 未运行，已启动，等待 8 秒...")
            self.root.after(8000, lambda: self._step_napcat(napcat_bat))
        else:
            self.status.config(text="QQ 已在运行")
            self._step_napcat(napcat_bat)

    def _step_napcat(self, napcat_bat):
        self.status.config(text="[2/3] 检查 NapCat...")
        if not self._port_listening(3002):
            if not napcat_bat.exists():
                messagebox.showerror("错误", f"找不到 {napcat_bat}")
                self.status.config(text="NapCat 启动脚本缺失")
                return
            self.status.config(text="NapCat 未运行，启动中...")
            subprocess.Popen(
                f'"{napcat_bat}" 10000',
                cwd=str(BRIDGE_DIR), shell=True)
            # 轮询等待 NapCat 就绪：每 5 秒查一次 3002，最多 24 次（2 分钟）
            self._napcat_poll_round = 0
            self.root.after(5000, lambda: self._after_napcat_start(napcat_bat))
        else:
            self.status.config(text="NapCat 已运行")
            self._step_bridge()

    def _napcat_boot_alive(self):
        """按进程名检测 NapCat 引导进程是否已在运行，防止重复拉起"""
        try:
            r = subprocess.run(
                ['powershell', '-NoProfile', '-Command',
                 'if (Get-Process NapCatWinBootMain -ErrorAction SilentlyContinue) { "1" } else { "0" }'],
                capture_output=True, text=True, timeout=8,
                creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0)
            return r.stdout.strip() == "1"
        except Exception:
            return False

    def _after_napcat_start(self, napcat_bat):
        """轮询 NapCat 就绪状态：3002 通了就继续，超时未通则检查是否在等扫码登录"""
        if self._port_listening(3002):
            self.status.config(text="NapCat 已就绪")
            self._step_bridge()
            return
        self._napcat_poll_round = getattr(self, "_napcat_poll_round", 0) + 1
        if self._napcat_poll_round >= 24:
            self.status.config(text="NapCat 未就绪，检查是否在等扫码...")
            if not self._check_napcat_login():
                self.status.config(text="NapCat 2 分钟内未监听 3002，请查看 NapCat 日志")
                messagebox.showwarning("提示", "NapCat 未能在 2 分钟内监听 3002 端口。\n可能原因：等待扫码登录、启动失败。\n详情请看状态栏与 NapCat 日志。")
            return
        if self._napcat_poll_round % 4 == 0:
            self.status.config(text=f"等待 NapCat 就绪...（{self._napcat_poll_round * 5}秒）")
        self.root.after(5000, lambda: self._after_napcat_start(napcat_bat))

    def _check_napcat_login(self):
        """读取最新 NapCat 日志，若在等扫码登录则弹窗展示二维码"""
        import re
        logs_dir = BRIDGE_DIR / "logs"
        if not logs_dir.exists():
            return False
        latest = max(logs_dir.glob("*.log"), key=lambda p: p.stat().st_mtime, default=None)
        if not latest:
            return False
        try:
            content = latest.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            return False
        if "二维码" in content or "扫码" in content:
            self._show_qrcode_window(latest)
            return True
        return False

    def _show_qrcode_window(self, log_file):
        """弹窗展示二维码图片 + 扫码提示，扫码后点按钮重查"""
        import re
        qr_path = None
        try:
            m = re.search(r'二维码已保存到\s*(\S+)', log_file.read_text(encoding="utf-8", errors="ignore"))
            if m:
                qr_path = Path(m.group(1).strip())
        except Exception as _e:
            _log_silent("扫码窗口: 解析日志取二维码路径失败", _e)
        if not qr_path or not qr_path.exists():
            qr_path = BRIDGE_DIR / "cache" / "qrcode.png"

        win = tk.Toplevel(self.root)
        win.title("NapCat 需要扫码登录")
        win.configure(bg=BG_WIDGET)
        win.resizable(False, False)
        tk.Label(win, text="NapCat 已启动但尚未登录\n请用手机 QQ 扫码登录小号",
                 bg=BG_WIDGET, fg="#F59E0B", font=("Segoe UI", 11, "bold"),
                 justify="center").pack(pady=10, padx=16)
        if qr_path and qr_path.exists():
            try:
                from PIL import Image, ImageTk
                img = Image.open(str(qr_path))
                img = img.resize((300, 300), Image.LANCZOS)
                self._qr_tk = ImageTk.PhotoImage(img)
                tk.Label(win, image=self._qr_tk, bg=BG_WIDGET).pack(padx=16, pady=4)
            except Exception as e:
                tk.Label(win, text=f"二维码加载失败: {e}\n手动打开: {qr_path}",
                         bg=BG_WIDGET, fg=FG).pack(padx=16, pady=8)
        else:
            tk.Label(win, text=f"未找到二维码图片\n请检查: {qr_path}", bg=BG_WIDGET, fg=FG).pack(padx=16, pady=8)
        tk.Button(win, text="我已扫码，重新检查", font=("Segoe UI", 10, "bold"),
                  bg=ACCENT, fg="white", command=lambda: self._recheck_napcat(win)).pack(pady=12)
        win.update_idletasks()
        try:
            win.geometry(f"+{self.root.winfo_x()+100}+{self.root.winfo_y()+100}")
        except Exception as _e:
            _log_silent("扫码窗定位失败", _e)

    def _recheck_napcat(self, win):
        """扫码后重新检查 3002 端口，通了就继续启动 bridge"""
        self.status.config(text="重新检查 NapCat 登录状态...")
        if self._port_listening(3002):
            win.destroy()
            self.status.config(text="NapCat 已登录，继续启动 Bridge")
            self._step_bridge()
        else:
            self.status.config(text="仍未检测到 3002 端口，请确认扫码完成或二维码已过期")

    def _step_bridge(self):
        self.status.config(text="[3/3] 检查 Bridge...")
        if self._bridge_alive():
            self.status.config(text="Bridge 已在运行")
            return
        if not PYW.exists():
            messagebox.showerror("错误", f"找不到 {PYW}，请检查本地 Python 环境")
            self.status.config(text="Bridge 启动失败：找不到本地 pythonw")
            return
        try:
            subprocess.Popen(
                [str(PYW), str(NAPCAT_BRIDGE_SCRIPT)],
                cwd=str(BRIDGE_DIR))
        except Exception as e:
            messagebox.showerror("Bridge 启动异常", str(e))
            self.status.config(text=f"Bridge 启动失败：{e}")
            return
        self.status.config(text="Bridge 启动中，3 秒后验证...")
        self._start_watchdog()
        self.root.after(3000, self._verify_bridge)

    def _kill_bridge(self):
        """清理残留 Bridge 进程"""
        try:
            subprocess.run(
                ['powershell', '-Command',
                 'Get-CimInstance Win32_Process -Filter "CommandLine LIKE \'%qq_bridge_napcat%\'" | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }'],
                capture_output=True, timeout=8,
                creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0)
        except Exception as _e:
            _log_silent("_kill_bridge: 清理残留 Bridge 进程失败", _e)

    def _process_alive(self, name):
        """按进程名检测是否存在"""
        try:
            r = subprocess.run(
                ['powershell', '-NoProfile', '-Command',
                 f'if (Get-Process {name} -ErrorAction SilentlyContinue) {{ "1" }} else {{ "0" }}'],
                capture_output=True, text=True, timeout=8,
                creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0)
            return r.stdout.strip() == "1"
        except Exception:
            return False

    def _bridge_alive(self):
        """按命令行关键字检测 bridge 进程"""
        try:
            r = subprocess.run(
                ['powershell', '-NoProfile', '-Command',
                 'if (Get-CimInstance Win32_Process -Filter "CommandLine LIKE \'%qq_bridge_napcat%\' AND ProcessId <> $PID") { "1" } else { "0" }'],
                capture_output=True, text=True, timeout=8,
                creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0)
            return r.stdout.strip() == "1"
        except Exception:
            return False

    def _start_watchdog(self):
        """启动守护进程 watchdog.ps1（隐藏窗口，未运行时才启动）"""
        watchdog_ps1 = Path(__file__).resolve().parent.parent / "companion-ui" / "tools" / "runtime" / "watchdog.ps1"
        if not watchdog_ps1.exists() or self._watchdog_alive():
            return
        try:
            subprocess.Popen(
                ['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass',
                 '-WindowStyle', 'Hidden', '-File', str(watchdog_ps1)],
                creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0)
            self.status.config(text="守护进程 watchdog 已启动")
        except Exception as _e:
            _log_silent("_start_watchdog: 启动守护进程失败", _e)

    def _watchdog_alive(self):
        """检测 watchdog.ps1 是否已在运行（排除检测进程自身）"""
        try:
            r = subprocess.run(
                ['powershell', '-NoProfile', '-Command',
                 'if (Get-CimInstance Win32_Process -Filter "CommandLine LIKE \'%watchdog.ps1%\' AND ProcessId <> $PID") { "1" } else { "0" }'],
                capture_output=True, text=True, timeout=8,
                creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0)
            return r.stdout.strip() == "1"
        except Exception:
            return False

    def _port_listening(self, port):
        """检测本机端口是否在监听"""
        import socket
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(1)
        try:
            s.connect(("127.0.0.1", port))
            s.close()
            return True
        except Exception:
            return False

    def _verify_bridge(self):
        """启动 3 秒后验证 Bridge 是否成功连接"""
        log_file = BRIDGE_DIR / "bridge.log"
        try:
            lines = log_file.read_text(encoding="utf-8").strip().split("\n")
            # 取最后 5 行检查
            recent = "\n".join(lines[-5:])
            if "已连接" in recent and "QQ Bridge" not in recent.split("\n")[-1]:
                # 最新一行不是启动行但历史中有"已连接"，说明连上了
                self.status.config(text="Bridge 已连接 ✓")
            elif "QQ Bridge" in recent:
                # 检查最新启动行之后有没有"已连接"
                last_start = max(i for i, l in enumerate(lines) if "QQ Bridge" in l)
                after_start = "\n".join(lines[last_start:])
                if "已连接" in after_start:
                    self.status.config(text="Bridge 已连接 ✓")
                else:
                    self.status.config(text="Bridge 启动但未连接，请检查 NapCat 是否运行")
            else:
                self.status.config(text="Bridge 状态未知，请查看 bridge.log")
        except Exception:
            self.status.config(text="无法读取 bridge.log，Bridge 可能未启动")


def now_iso():
    """[交办单4 新建] 本地时间 ISO 串 —— 本文件原无时间函数，此处新建等价小函数"""
    from datetime import datetime as _dt
    return _dt.now().isoformat()


# ---------------------------------------------------------------------------
# 通用静默异常落盘（交办单4 · 2026-10-12）：admin_silent.log，超 1MB 轮转
# 本文件原无日志设施；注入的 except 分支统一落此处（排查用）
# ---------------------------------------------------------------------------
SILENT_LOG_FILE = Path(__file__).with_name("admin_silent.log")
SILENT_MAX_BYTES = 1024 * 1024


def _rotate_silent_log():
    """超 1MB 轮转：admin_silent.log → admin_silent.log.1（只留 1 份）"""
    try:
        if (SILENT_LOG_FILE.exists()
                and SILENT_LOG_FILE.stat().st_size > SILENT_MAX_BYTES):
            old = SILENT_LOG_FILE.with_name("admin_silent.log.1")
            if old.exists():
                old.unlink()
            SILENT_LOG_FILE.replace(old)
    except Exception:
        pass


def _log_silent(where, exc=None):
    """[ISO时间] 说明 异常repr —— 静默异常落盘（排查用）"""
    try:
        _rotate_silent_log()
        with open(SILENT_LOG_FILE, "a", encoding="utf-8") as f:
            f.write("[%s] %s %r\n" % (now_iso(), where, exc))
    except Exception:
        pass


if __name__ == "__main__":
    root = tk.Tk()
    ContactManager(root)
    root.mainloop()
