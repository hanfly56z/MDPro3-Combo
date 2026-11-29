using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Windows.Forms;

internal static class Setup
{
    private const string Manifest = ".mdpro3-combo-files";
    private const string Loading = ".mdpro3-combo-installing";
    private const string PluginPath = "BepInEx/plugins/MDPro3Combo";
    private const string App = "MDPro3 · Combo 推导 v1.0.6";
    private const string RestoreLabel = "一键恢复原版";
    private const string LoaderConfig = "BepInEx/config/BepInEx.cfg";
    private const string ConfigBackup = "MDPro3.Combo.Backup";
    private static readonly string[] Generated = {
        "BepInEx/ErrorLog.log", "BepInEx/LogOutput.log", "BepInEx/cache/chainloader_typeloader.dat"
    };

    [STAThread]
    private static int Main(string[] args)
    {
        string target = args.FirstOrDefault(value => !value.StartsWith("--", StringComparison.Ordinal))
                        ?? DefaultDirectory();
        bool install = args.Contains("--install"), restore = args.Contains("--restore");
        if (install || restore)
        {
            try
            {
                if (install && restore)
                    throw new ArgumentException("请分别运行 --install 或 --restore。");
                if (install) Install(target);
                else Restore(target);
                return 0;
            }
            catch (Exception error)
            {
                if (args.Contains("--quiet"))
                    Console.Error.WriteLine(error.Message);
                else
                    MessageBox.Show(error.Message, App, MessageBoxButtons.OK, MessageBoxIcon.Error);
                return 1;
            }
        }
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        Application.Run(new SetupWindow(target));
        return 0;
    }

    private static string DefaultDirectory()
    {
        string path = AppDomain.CurrentDomain.BaseDirectory;
        if (File.Exists(Path.Combine(path, "MDPro3.exe")))
            return path;
        var parent = Directory.GetParent(path.TrimEnd('\\'));
        if (parent != null && File.Exists(Path.Combine(parent.FullName, "MDPro3.exe")))
            return parent.FullName;
        return path;
    }

    private static string At(string root, string relative)
    {
        string path = Path.GetFullPath(Path.Combine(root, relative.Replace('/', Path.DirectorySeparatorChar)));
        if (!IsInside(root, path))
            throw new InvalidDataException("安装清单含有无效路径。");
        return path;
    }

    private static bool IsInside(string root, string path)
    {
        string prefix = root.TrimEnd(Path.DirectorySeparatorChar) + Path.DirectorySeparatorChar;
        return path != null && !string.Equals(root, path, StringComparison.OrdinalIgnoreCase) &&
               path.StartsWith(prefix, StringComparison.OrdinalIgnoreCase);
    }

    private static string Validate(string target)
    {
        string root = Path.GetFullPath(target.Trim());
        if (root.Length > Path.GetPathRoot(root).Length)
            root = root.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
        string exe = At(root, "MDPro3.exe");
        if (!File.Exists(exe))
            throw new FileNotFoundException("请选中包含 MDPro3.exe 的游戏目录。");
        foreach (var process in Process.GetProcessesByName("MDPro3"))
        {
            using (process)
            {
                string name;
                try { name = process.MainModule.FileName; }
                catch (InvalidOperationException) { continue; }
                if (string.Equals(name, exe, StringComparison.OrdinalIgnoreCase))
                    throw new IOException("请先关闭此目录的 MDPro3，再安装或恢复。");
            }
        }
        return root;
    }

    private static string Hash(Stream input)
    {
        using (var sha = SHA256.Create())
            return BitConverter.ToString(sha.ComputeHash(input)).Replace("-", "").ToLowerInvariant();
    }

    private static string Hash(string path)
    {
        using (var input = File.OpenRead(path))
            return Hash(input);
    }

    private static void Expect(string root, string path, string hash)
    {
        string file = At(root, path);
        if (!File.Exists(file) || !string.Equals(Hash(file), hash, StringComparison.OrdinalIgnoreCase))
            throw new IOException("此游戏文件与安装包支持的 MDPro3 Windows x64 发行版不匹配：" + path);
    }

    private static string[] ReadList(string path)
    {
        return File.Exists(path) ? File.ReadAllLines(path, Encoding.UTF8) : new string[0];
    }

    private static void Install(string target)
    {
        string root = Validate(target);
        Expect(root, "GameAssembly.dll", "9bcaade8bc22be654f030b418373f5d1e1732a66cc45287e98d325c9630e8aee");
        Expect(root, "MDPro3_Data/il2cpp_data/Metadata/global-metadata.dat", "18f4ee7ca0f596fcc2a77995bbe21f6ee5e6103ce3cea62689c3706f0e0258ea");
        Expect(root, "MDPro3_Data/Plugins/x86_64/ygoserver.dll", "171ebd0b8712d566a38a7e62341e7dfd4ee8dbf73f433ee053ec1228e46fa33d");
        string manifest = At(root, Manifest), pending = At(root, Loading);
        if (File.Exists(pending))
            throw new IOException("上次安装未结束。请先点击「" + RestoreLabel + "」。");

        var owned = ReadList(manifest).ToList();
        var additions = new List<ZipArchiveEntry>();
        var records = new List<string>();
        using (var payload = Assembly.GetExecutingAssembly().GetManifestResourceStream("payload.zip"))
        using (var zip = new ZipArchive(payload, ZipArchiveMode.Read))
        {
            foreach (var entry in zip.Entries.Where(entry => entry.Name.Length != 0))
            {
                if (entry.FullName == "Expansions/.mdpro3-combo" && Directory.Exists(At(root, "Expansions")))
                    continue;
                string path = At(root, entry.FullName), expected;
                using (var input = entry.Open()) expected = Hash(input);
                if (File.Exists(path))
                {
                    if (Hash(path) != expected)
                        throw new IOException("已有同名文件且内容不同，请先点击「" + RestoreLabel + "」：" + entry.FullName);
                    continue;
                }
                additions.Add(entry);
                records.Add(expected + "\t" + entry.FullName);
            }
            if (records.Count == 0)
                return;
            if (!Directory.Exists(At(root, "BepInEx")))
                records.AddRange(Generated.Select(path => "generated\t" + path));
            File.WriteAllLines(pending, records, Encoding.UTF8);
            try
            {
                foreach (var entry in additions)
                {
                    string path = At(root, entry.FullName), staged = path + ".combo-copy";
                    Directory.CreateDirectory(Path.GetDirectoryName(path));
                    try
                    {
                        using (var source = entry.Open())
                        using (var output = File.Open(staged, FileMode.CreateNew))
                            source.CopyTo(output);
                        File.Move(staged, path);
                    }
                    catch
                    {
                        if (File.Exists(staged)) File.Delete(staged);
                        throw;
                    }
                }
                File.WriteAllLines(manifest, owned.Concat(records).Distinct(), Encoding.UTF8);
                File.Delete(pending);
            }
            catch
            {
                RemoveOwned(root, records);
                File.Delete(pending);
                throw;
            }
        }
    }

    private static string Restore(string target, IProgress<string> progress = null)
    {
        string root = Validate(target);
        string manifest = At(root, Manifest), pending = At(root, Loading);
        var records = ReadList(manifest).Concat(ReadList(pending)).Distinct().ToArray();
        if (records.Length == 0)
            return "当前没有需要恢复的 Combo 安装。";
        string configBackup = null;
        var retained = RemoveOwned(root, records, progress, backup => configBackup = backup);
        File.Delete(pending);
        if (retained.Count != 0)
        {
            File.WriteAllLines(manifest, retained, Encoding.UTF8);
            throw new IOException("保留了安装后被改动的文件：" + string.Join("、", retained.Select(line => line.Split('\t')[1])));
        }
        File.Delete(manifest);
        string status = Directory.Exists(At(root, "BepInEx"))
            ? "已移除 Combo。BepInEx 中其他文件已保留。"
            : "已恢复原版，可以重新安装。";
        return configBackup == null ? status : status + " 自定义配置已备份到 " + ConfigBackup + "。";
    }

    private static string NormalizeNewlines(string value)
    {
        return value.Replace("\r\n", "\n");
    }

    private static bool IsPackagedConfig(string path)
    {
        using (var payload = Assembly.GetExecutingAssembly().GetManifestResourceStream("payload.zip"))
        using (var zip = new ZipArchive(payload, ZipArchiveMode.Read))
        using (var original = new StreamReader(zip.GetEntry(LoaderConfig).Open(), Encoding.UTF8))
            return string.Equals(NormalizeNewlines(File.ReadAllText(path, Encoding.UTF8)),
                                 NormalizeNewlines(original.ReadToEnd()), StringComparison.Ordinal);
    }

    private static string PreserveConfig(string root, string path)
    {
        string relative = ConfigBackup + "/BepInEx-" + Guid.NewGuid().ToString("N") + ".cfg";
        string backup = At(root, relative);
        Directory.CreateDirectory(Path.GetDirectoryName(backup));
        File.Move(path, backup);
        return relative;
    }

    private static List<string> RemoveOwned(string root, IList<string> records, IProgress<string> progress = null,
                                            Action<string> configBackedUp = null)
    {
        var retained = new List<string>();
        var directories = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        bool hadLoaderFiles = false;
        for (int index = 0; index < records.Count; index++)
        {
            if (progress != null && (index % 16 == 0 || index == records.Count - 1))
                progress.Report(string.Format("正在恢复原版… 已检查 {0} / {1} 项", index, records.Count));
            string line = records[index];
            string[] pair = line.Split('\t');
            bool generated = pair.Length == 2 && pair[0] == "generated" && Generated.Contains(pair[1]);
            if (pair.Length != 2 || (pair[0].Length != 64 && !generated))
                throw new InvalidDataException("安装清单无效。");
            string path = At(root, pair[1]);
            hadLoaderFiles |= pair[1].StartsWith("BepInEx/", StringComparison.OrdinalIgnoreCase);
            if (File.Exists(path))
            {
                bool config = string.Equals(pair[1], LoaderConfig, StringComparison.OrdinalIgnoreCase);
                if (generated || Hash(path) == pair[0] || (config && IsPackagedConfig(path)))
                    File.Delete(path);
                else if (config && configBackedUp != null)
                    configBackedUp(PreserveConfig(root, path));
                else
                {
                    retained.Add(line);
                    continue;
                }
            }
            for (string directory = Path.GetDirectoryName(path); IsInside(root, directory);
                 directory = Path.GetDirectoryName(directory))
                directories.Add(directory);
        }
        if (hadLoaderFiles)
        {
            directories.Add(At(root, "BepInEx"));
            foreach (string folder in new[] { "cache", "config", "core", "interop", "patchers", "plugins", "unity-libs" })
                directories.Add(At(root, "BepInEx/" + folder));
        }
        foreach (string directory in directories.OrderByDescending(path => path.Length))
            if (Directory.Exists(directory) && (File.GetAttributes(directory) & FileAttributes.ReparsePoint) == 0 &&
                !Directory.EnumerateFileSystemEntries(directory).Any())
                Directory.Delete(directory);
        return retained;
    }

    private sealed class SetupWindow : Form
    {
        private readonly TextBox folder;
        private readonly Label status;
        private readonly Button browse, install, restore;
        private bool working;

        public SetupWindow(string target)
        {
            Text = App;
            ClientSize = new Size(618, 205);
            StartPosition = FormStartPosition.CenterScreen;
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = false;
            Font = new Font("Microsoft YaHei UI", 10);
            var label = new Label { Text = "MDPro3 游戏目录", Left = 18, Top = 21, AutoSize = true };
            folder = new TextBox { Text = target, Left = 20, Top = 52, Width = 477 };
            browse = new Button { Text = "浏览…", Left = 509, Top = 49, Width = 88, Height = 30 };
            browse.Click += delegate
            {
                using (var dialog = new FolderBrowserDialog { SelectedPath = folder.Text })
                    if (dialog.ShowDialog(this) == DialogResult.OK) folder.Text = dialog.SelectedPath;
            };
            status = new Label { Left = 20, Top = 96, Width = 580, Height = 51 };
            install = new Button { Text = "安装", Left = 20, Top = 158, Width = 130, Height = 32 };
            restore = new Button { Text = RestoreLabel, Left = 160, Top = 158, Width = 150, Height = 32 };
            install.Click += delegate { Change(true); };
            restore.Click += delegate { Change(false); };
            folder.TextChanged += delegate { Status(); };
            Controls.AddRange(new Control[] { label, folder, browse, status, install, restore });
            Status();
        }

        private void Status()
        {
            bool game = File.Exists(Path.Combine(folder.Text, "MDPro3.exe"));
            bool installed = game && File.Exists(Path.Combine(folder.Text, PluginPath, "MDPro3.Combo.dll"));
            install.Enabled = game;
            restore.Enabled = game && (File.Exists(Path.Combine(folder.Text, Manifest)) ||
                                       File.Exists(Path.Combine(folder.Text, Loading)));
            status.Text = installed ? "已安装。打开 MDPro3 后，在主菜单选择「Combo 推导」。"
                : game ? "关闭游戏后可以安装。适用于 MDPro3 Windows x64。"
                       : "请选择包含 MDPro3.exe 的目录。";
        }

        private async void Change(bool installing)
        {
            string target = folder.Text;
            working = true;
            install.Enabled = restore.Enabled = folder.Enabled = browse.Enabled = false;
            status.Text = installing ? "正在部署插件…" : "正在恢复原版…";
            var progress = new Progress<string>(message => { if (working) status.Text = message; });
            try
            {
                string result = await System.Threading.Tasks.Task.Run(delegate
                {
                    if (!installing)
                        return Restore(target, progress);
                    Install(target);
                    return null;
                });
                Status();
                if (result != null)
                    status.Text = result;
            }
            catch (Exception error)
            {
                Status();
                status.Text = error.Message;
            }
            finally
            {
                working = false;
                folder.Enabled = browse.Enabled = true;
            }
        }
    }
}
