/* Everstay 一键安装器（由 build_installer.py 用 .NET csc 编译）。

功能：
  - 解压内嵌 payload.zip 到用户目录（默认 %LOCALAPPDATA%\\Programs\\Everstay）
  - 用随包的 runtime\\python 在安装目录离线创建 .venv，并从 wheelhouse 安装全部依赖
  - 初始化用户数据空目录（不覆盖已有个人数据）
  - 创建开始菜单/桌面快捷方式（可选）
  - 可选安装后启动 Everstay
  - 支持 /S、--silent --dir <path> --no-shortcuts --no-launch --shortcut-dir <dir>
*/
using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Text;
using System.Threading;
using System.Windows.Forms;

[assembly: AssemblyTitle("Everstay Setup")]
[assembly: AssemblyDescription("Everstay one-click installer")]
[assembly: AssemblyProduct("Everstay")]

namespace EverstaySetup
{
    internal static class Program
    {
        [STAThread]
        private static int Main(string[] args)
        {
            Options opt = Options.Parse(args);
            if (opt.Silent)
            {
                return RunInstall(opt, null);
            }
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            using (InstallForm form = new InstallForm(opt))
            {
                Application.Run(form);
                return form.ExitCode;
            }
        }

        internal static int RunInstall(Options opt, InstallForm form)
        {
            string target = Path.GetFullPath(opt.TargetDir);
            string logFile = Path.Combine(target, "install.log");
            StringBuilder log = new StringBuilder();
            try
            {
                Directory.CreateDirectory(target);
                LogBoth(log, form, logFile, "Everstay setup start: target=" + target);

                Report(form, log, logFile, "正在解压程序文件…", 15);
                ExtractPayload(target, log, form, logFile);

                string[] dataDirs = new string[]
                {
                    Path.Combine(target, "companion-ui", "人格"),
                    Path.Combine(target, "companion-ui", "记忆"),
                    Path.Combine(target, "companion-ui", "他"),
                    Path.Combine(target, "companion-ui", "聊天记录"),
                    Path.Combine(target, "api_brain", "memories")
                };
                foreach (string d in dataDirs)
                {
                    Directory.CreateDirectory(d);
                }

                string runtimePy = Path.Combine(target, "runtime", "python", "python.exe");
                string venvDir = Path.Combine(target, ".venv");
                string venvPy = Path.Combine(target, ".venv", "Scripts", "python.exe");
                string wheelhouse = Path.Combine(target, "wheelhouse");

                if (!File.Exists(runtimePy))
                {
                    throw new Exception("安装包内缺少 runtime\\python\\python.exe");
                }

                if (opt.ReinstallVenv && Directory.Exists(venvDir))
                {
                    LogBoth(log, form, logFile, "Removing old .venv ...");
                    Directory.Delete(venvDir, true);
                }

                if (!File.Exists(venvPy))
                {
                    Report(form, log, logFile, "正在创建运行环境（首次约需几十秒）…", 35);
                    RunHidden(runtimePy, "-m venv \".venv\"", target, log, form, logFile, 180000);

                    Report(form, log, logFile, "正在离线安装依赖（无需联网）…", 60);
                    string pipArgs = "-m pip install --no-index --find-links \"" + wheelhouse +
                                     "\" --disable-pip-version-check -r requirements.txt -r requirements-qq.txt";
                    RunHidden(venvPy, pipArgs, target, log, form, logFile, 480000);
                }
                else
                {
                    LogBoth(log, form, logFile, "Existing .venv found, skip runtime venv creation.");
                }

                Report(form, log, logFile, "正在校验依赖…", 85);
                RunHidden(venvPy,
                    "-c \"import webview, cnlunar, PIL, requests, websockets; print('deps ok')\"",
                    target, log, form, logFile, 60000);

                if (!opt.NoShortcuts)
                {
                    Report(form, log, logFile, "正在创建快捷方式…", 93);
                    string pythonw = Path.Combine(target, ".venv", "Scripts", "pythonw.exe");
                    string everstay = Path.Combine(target, "Everstay.pyw");
                    string appIcon = Path.Combine(target, "companion-ui", "assets", "app.ico");
                    if (!File.Exists(pythonw) || !File.Exists(everstay))
                    {
                        throw new Exception("缺少启动文件：pythonw.exe 或 Everstay.pyw");
                    }
                    if (!File.Exists(appIcon)) appIcon = null;
                    string shortcutDirs = opt.ShortcutDir;
                    if (!string.IsNullOrEmpty(shortcutDirs))
                    {
                        Directory.CreateDirectory(shortcutDirs);
                        CreateShortcut(Path.Combine(shortcutDirs, "Everstay.lnk"), pythonw, "\"" + everstay + "\"", target, appIcon, log, form, logFile);
                    }
                    else
                    {
                        string startMenu = Environment.GetFolderPath(Environment.SpecialFolder.Programs);
                        if (!string.IsNullOrEmpty(startMenu))
                        {
                            Directory.CreateDirectory(startMenu);
                            CreateShortcut(Path.Combine(startMenu, "Everstay.lnk"), pythonw, "\"" + everstay + "\"", target, appIcon, log, form, logFile);
                        }
                        if (opt.DesktopShortcut)
                        {
                            string desktop = Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
                            if (!string.IsNullOrEmpty(desktop))
                            {
                                Directory.CreateDirectory(desktop);
                                CreateShortcut(Path.Combine(desktop, "Everstay.lnk"), pythonw, "\"" + everstay + "\"", target, appIcon, log, form, logFile);
                            }
                        }
                    }
                }

                Report(form, log, logFile, "安装完成。", 100);
                LogBoth(log, form, logFile, "Everstay setup success.");
                File.WriteAllText(logFile, log.ToString(), new UTF8Encoding(false));

                if (opt.Silent && opt.LaunchAfterInstall)
                {
                    LaunchApp(target);
                }
                return 0;
            }
            catch (Exception ex)
            {
                LogBoth(log, form, logFile, "ERROR: " + ex.ToString());
                try { File.WriteAllText(logFile, log.ToString(), new UTF8Encoding(false)); } catch { }
                if (form == null)
                {
                    return 1;
                }
                throw;
            }
        }

        internal static void LaunchApp(string target)
        {
            string pythonw = Path.Combine(target, ".venv", "Scripts", "pythonw.exe");
            string everstay = Path.Combine(target, "Everstay.pyw");
            if (File.Exists(pythonw) && File.Exists(everstay))
            {
                Process.Start(new ProcessStartInfo(pythonw, "\"" + everstay + "\"")
                {
                    WorkingDirectory = target,
                    UseShellExecute = false
                });
            }
        }

        private static void ExtractPayload(string target, StringBuilder log, InstallForm form, string logFile)
        {
            Assembly asm = Assembly.GetExecutingAssembly();
            string resName = null;
            foreach (string n in asm.GetManifestResourceNames())
            {
                if (n == "payload.zip" || n.EndsWith(".payload.zip", StringComparison.OrdinalIgnoreCase) ||
                    n.EndsWith("payload.zip", StringComparison.OrdinalIgnoreCase))
                {
                    resName = n;
                    break;
                }
            }
            if (resName == null)
            {
                throw new Exception("安装包内缺少 payload.zip 资源");
            }
            string tmpZip = Path.Combine(Path.GetTempPath(), "everstay_payload_" + Guid.NewGuid().ToString("N") + ".zip");
            try
            {
                using (Stream input = asm.GetManifestResourceStream(resName))
                using (FileStream output = File.Create(tmpZip))
                {
                    if (input == null) throw new Exception("无法读取内嵌 payload.zip");
                    input.CopyTo(output);
                }

                string root = Path.GetFullPath(target);
                if (!root.EndsWith(Path.DirectorySeparatorChar.ToString()))
                {
                    root += Path.DirectorySeparatorChar;
                }
                using (ZipArchive archive = ZipFile.OpenRead(tmpZip))
                {
                    foreach (ZipArchiveEntry entry in archive.Entries)
                    {
                        string rel = entry.FullName.Replace('/', Path.DirectorySeparatorChar);
                        if (string.IsNullOrEmpty(rel)) continue;
                        string dest = Path.GetFullPath(Path.Combine(target, rel));
                        if (!dest.StartsWith(root, StringComparison.OrdinalIgnoreCase))
                        {
                            throw new Exception("非法压缩包路径：" + entry.FullName);
                        }
                        if (entry.FullName.EndsWith("/"))
                        {
                            Directory.CreateDirectory(dest);
                            continue;
                        }
                        string parent = Path.GetDirectoryName(dest);
                        if (!string.IsNullOrEmpty(parent)) Directory.CreateDirectory(parent);
                        if (File.Exists(dest)) File.Delete(dest);
                        entry.ExtractToFile(dest, true);
                    }
                }
                LogBoth(log, form, logFile, "Extracted payload to " + target);
            }
            finally
            {
                try { if (File.Exists(tmpZip)) File.Delete(tmpZip); } catch { }
            }
        }

        private static void RunHidden(string fileName, string arguments, string cwd,
            StringBuilder log, InstallForm form, string logFile, int timeoutMs)
        {
            LogBoth(log, form, logFile, "RUN: " + fileName + " " + arguments);
            ProcessStartInfo psi = new ProcessStartInfo(fileName, arguments);
            psi.WorkingDirectory = cwd;
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            psi.RedirectStandardOutput = true;
            psi.RedirectStandardError = true;
            psi.StandardOutputEncoding = Encoding.UTF8;
            psi.StandardErrorEncoding = Encoding.UTF8;
            using (Process p = new Process())
            {
                p.StartInfo = psi;
                p.Start();
                string stdout = p.StandardOutput.ReadToEnd();
                string stderr = p.StandardError.ReadToEnd();
                if (!p.WaitForExit(timeoutMs))
                {
                    try { p.Kill(); } catch { }
                    throw new Exception("命令超时：" + Path.GetFileName(fileName));
                }
                if (!string.IsNullOrEmpty(stdout)) LogBoth(log, form, logFile, stdout.TrimEnd());
                if (!string.IsNullOrEmpty(stderr)) LogBoth(log, form, logFile, stderr.TrimEnd());
                if (p.ExitCode != 0)
                {
                    throw new Exception("命令失败 (exit " + p.ExitCode + ")：" + Path.GetFileName(fileName));
                }
            }
        }

        private static void CreateShortcut(string lnkPath, string targetPath, string arguments,
            string workingDir, string iconPath, StringBuilder log, InstallForm form, string logFile)
        {
            Type shellType = Type.GetTypeFromProgID("WScript.Shell");
            if (shellType == null) throw new Exception("当前系统不支持创建快捷方式（WScript.Shell 不可用）");
            object shell = Activator.CreateInstance(shellType);
            object shortcut = shellType.InvokeMember("CreateShortcut", BindingFlags.InvokeMethod, null, shell,
                new object[] { lnkPath });
            Type st = shortcut.GetType();
            st.InvokeMember("TargetPath", BindingFlags.SetProperty, null, shortcut, new object[] { targetPath });
            st.InvokeMember("Arguments", BindingFlags.SetProperty, null, shortcut, new object[] { arguments });
            st.InvokeMember("WorkingDirectory", BindingFlags.SetProperty, null, shortcut, new object[] { workingDir });
            st.InvokeMember("Description", BindingFlags.SetProperty, null, shortcut, new object[] { "Everstay" });
            if (!string.IsNullOrEmpty(iconPath))
            {
                st.InvokeMember("IconLocation", BindingFlags.SetProperty, null, shortcut, new object[] { iconPath + ",0" });
            }
            st.InvokeMember("Save", BindingFlags.InvokeMethod, null, shortcut, null);
            LogBoth(log, form, logFile, "Shortcut created: " + lnkPath);
        }

        private static void LogBoth(StringBuilder log, InstallForm form, string logFile, string msg)
        {
            log.AppendLine("[" + DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss") + "] " + msg);
            if (form != null) form.SetStatus(msg);
        }

        private static void Report(InstallForm form, StringBuilder log, string logFile, string status, int percent)
        {
            LogBoth(log, form, logFile, status);
            if (form != null) form.SetProgress(percent);
        }
    }

    internal sealed class Options
    {
        public bool Silent;
        public string TargetDir;
        public bool NoShortcuts;
        public bool DesktopShortcut = true;
        public bool LaunchAfterInstall;
        public bool ReinstallVenv;
        public bool SkipConfirm;
        public string ShortcutDir;

        public static Options Parse(string[] args)
        {
            Options o = new Options();
            string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            o.TargetDir = Path.Combine(local, "Programs", "Everstay");
            for (int i = 0; i < args.Length; i++)
            {
                string a = args[i];
                if (a == "/S" || a == "--silent") o.Silent = true;
                else if (a == "--no-shortcuts") o.NoShortcuts = true;
                else if (a == "--no-launch") o.LaunchAfterInstall = false;
                else if (a == "--launch") o.LaunchAfterInstall = true;
                else if (a == "--desktop-shortcut") o.DesktopShortcut = true;
                else if (a == "--no-desktop-shortcut") o.DesktopShortcut = false;
                else if (a == "--reinstall-venv") o.ReinstallVenv = true;
                else if (a == "--yes") o.SkipConfirm = true;
                else if (a == "--dir" && i + 1 < args.Length) o.TargetDir = args[++i];
                else if (a == "--shortcut-dir" && i + 1 < args.Length) o.ShortcutDir = args[++i];
            }
            return o;
        }
    }

    internal sealed class InstallForm : Form
    {
        private readonly Options opt;
        private readonly TextBox txtDir;
        private readonly CheckBox chkDesktop;
        private readonly Button btnInstall;
        private readonly Button btnBrowse;
        private readonly Button btnCancel;
        private readonly Label lblStatus;
        private readonly ProgressBar progress;
        public int ExitCode = 0;

        public InstallForm(Options options)
        {
            opt = options;
            Text = "Everstay 安装";
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = false;
            StartPosition = FormStartPosition.CenterScreen;
            ClientSize = new Size(520, 250);
            Font = new Font("Microsoft YaHei UI", 9F);

            Label title = new Label();
            title.Text = "Everstay · 一键安装";
            title.Font = new Font("Microsoft YaHei UI", 14F, FontStyle.Bold);
            title.AutoSize = true;
            title.Location = new Point(22, 18);
            Controls.Add(title);

            Label desc = new Label();
            desc.Text = "将程序、Python 运行时和全部依赖安装到本机，无需另装环境。";
            desc.AutoSize = true;
            desc.Location = new Point(24, 52);
            Controls.Add(desc);

            Label lblDir = new Label();
            lblDir.Text = "安装目录：";
            lblDir.AutoSize = true;
            lblDir.Location = new Point(24, 88);
            Controls.Add(lblDir);

            txtDir = new TextBox();
            txtDir.Text = opt.TargetDir;
            txtDir.Location = new Point(100, 84);
            txtDir.Size = new Size(330, 25);
            Controls.Add(txtDir);

            btnBrowse = new Button();
            btnBrowse.Text = "浏览…";
            btnBrowse.Location = new Point(438, 83);
            btnBrowse.Size = new Size(58, 27);
            btnBrowse.Click += new EventHandler(BrowseClick);
            Controls.Add(btnBrowse);

            chkDesktop = new CheckBox();
            chkDesktop.Text = "创建桌面快捷方式";
            chkDesktop.Checked = true;
            chkDesktop.AutoSize = true;
            chkDesktop.Location = new Point(100, 120);
            Controls.Add(chkDesktop);

            progress = new ProgressBar();
            progress.Location = new Point(24, 154);
            progress.Size = new Size(472, 18);
            progress.Minimum = 0;
            progress.Maximum = 100;
            Controls.Add(progress);

            lblStatus = new Label();
            lblStatus.Text = "准备就绪。";
            lblStatus.AutoEllipsis = true;
            lblStatus.Location = new Point(24, 180);
            lblStatus.Size = new Size(472, 22);
            Controls.Add(lblStatus);

            btnInstall = new Button();
            btnInstall.Text = "一键安装";
            btnInstall.Location = new Point(316, 210);
            btnInstall.Size = new Size(90, 28);
            btnInstall.Click += new EventHandler(InstallClick);
            Controls.Add(btnInstall);

            btnCancel = new Button();
            btnCancel.Text = "取消";
            btnCancel.Location = new Point(412, 210);
            btnCancel.Size = new Size(76, 28);
            btnCancel.Click += new EventHandler(CancelClick);
            Controls.Add(btnCancel);

            AcceptButton = btnInstall;
            CancelButton = btnCancel;
        }

        private void BrowseClick(object sender, EventArgs e)
        {
            using (FolderBrowserDialog dlg = new FolderBrowserDialog())
            {
                dlg.Description = "选择 Everstay 安装目录";
                dlg.SelectedPath = txtDir.Text;
                if (dlg.ShowDialog(this) == DialogResult.OK)
                {
                    txtDir.Text = dlg.SelectedPath;
                }
            }
        }

        private void CancelClick(object sender, EventArgs e)
        {
            Close();
        }

        private void InstallClick(object sender, EventArgs e)
        {
            string dir = txtDir.Text.Trim();
            if (string.IsNullOrEmpty(dir))
            {
                MessageBox.Show(this, "请填写安装目录。", "Everstay 安装", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return;
            }
            opt.TargetDir = dir;
            if (!opt.SkipConfirm && Directory.Exists(dir) && Directory.GetFileSystemEntries(dir).Length > 0)
            {
                DialogResult dr = MessageBox.Show(this,
                    "目标目录已有文件：\n" + dir + "\n\n继续安装会覆盖程序文件，但不会删除现有角色数据、记忆和凭据。继续吗？",
                    "Everstay 安装", MessageBoxButtons.YesNo, MessageBoxIcon.Question);
                if (dr != DialogResult.Yes) return;
            }
            opt.Silent = false;
            opt.DesktopShortcut = chkDesktop.Checked;
            opt.LaunchAfterInstall = false;
            btnInstall.Enabled = false;
            btnBrowse.Enabled = false;
            txtDir.Enabled = false;
            chkDesktop.Enabled = false;
            Thread t = new Thread(delegate()
            {
                int rc = 0;
                string err = null;
                try
                {
                    rc = Program.RunInstall(opt, this);
                }
                catch (Exception ex)
                {
                    rc = 1;
                    err = ex.Message;
                }
                try
                {
                    BeginInvoke(new Action(delegate()
                    {
                        if (rc == 0)
                        {
                            DialogResult r = MessageBox.Show(this,
                                "Everstay 安装完成。\n安装目录：" + opt.TargetDir + "\n\n现在启动吗？",
                                "Everstay 安装", MessageBoxButtons.YesNo, MessageBoxIcon.Information);
                            if (r == DialogResult.Yes) Program.LaunchApp(opt.TargetDir);
                            ExitCode = 0;
                            Close();
                        }
                        else
                        {
                            SetStatus("安装失败：" + (err ?? "未知错误"));
                            MessageBox.Show(this, "安装失败：\n" + (err ?? "未知错误"),
                                "Everstay 安装", MessageBoxButtons.OK, MessageBoxIcon.Error);
                            btnInstall.Enabled = true;
                            btnBrowse.Enabled = true;
                            txtDir.Enabled = true;
                            chkDesktop.Enabled = true;
                        }
                    }));
                }
                catch { }
            });
            t.IsBackground = true;
            t.Start();
        }

        public void SetStatus(string text)
        {
            if (InvokeRequired)
            {
                BeginInvoke(new Action(delegate() { SetStatus(text); }));
                return;
            }
            lblStatus.Text = text;
            lblStatus.Refresh();
        }

        public void SetProgress(int value)
        {
            if (InvokeRequired)
            {
                BeginInvoke(new Action(delegate() { SetProgress(value); }));
                return;
            }
            if (value < 0) value = 0;
            if (value > 100) value = 100;
            progress.Value = value;
            progress.Refresh();
        }
    }
}