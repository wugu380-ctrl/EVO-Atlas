using System;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Windows.Forms;

[assembly:AssemblyTitle("Atlas EVO 离线演示 0.16.2")]
[assembly:AssemblyProduct("Atlas EVO 离线演示")]
[assembly:AssemblyVersion("0.16.2.0")]

internal static class Setup
{
    public const string Title = "Atlas EVO 离线演示 0.16.2";
    const string Signature = "AtlasEvoDemo/current-user/1";
    const string Missing = "-";
    const string ProgramName = "AtlasEvoDemo.exe";
    const string DemoArguments = "--demo";
    const string LinkName = "Atlas EVO 离线演示.lnk";

    [STAThread]
    static int Main(string[] args)
    {
        // Verification must never resolve a user folder, open a window, start
        // the payload, create a shortcut, or write a file.
        bool update=args.Length==1 && args[0]=="--update-existing";
        if (args.Length != 0 && !update)
        {
            if (args.Length != 1 || args[0] != "--verify") return 2;
            try
            {
                string hash = VerifyPayload();
                string[] sample = Parse(Signature + "\n" + hash + "\n-");
                return sample[1] == hash && !ValidHash("wrong") ? 0 : 4;
            }
            catch { return 3; }
        }
        using (Mutex gate = new Mutex(false, @"Local\AtlasEvoDemo.Setup.1"))
        {
            try
            {
                try { if (!gate.WaitOne(0)) return 5; }
                catch (AbandonedMutexException) { }
                if(update) {
                    try {
                        var installed=new Installation();
                        if(!installed.Installed) return 7;
                        installed.Apply(false,false,true);
                        return 0;
                    } catch(IOException) { return 8; }
                      catch(Exception) { return 9; }
                }
                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
                Application.Run(new Wizard(new Installation()));
                return 0;
            }
            catch (Exception e)
            {
                MessageBox.Show(e.Message,Title,MessageBoxButtons.OK,MessageBoxIcon.Warning);
                return 1;
            }
        }
    }

    static Stream Embedded(string key)
    {
        Stream s = Assembly.GetExecutingAssembly().GetManifestResourceStream(key);
        if (s == null) throw new InvalidDataException("缺少安装资源。");
        return s;
    }

    static string Hash(Stream stream)
    {
        using (SHA256 sha = SHA256.Create())
            return BitConverter.ToString(sha.ComputeHash(stream)).Replace("-","");
    }

    static string HashFile(string path)
    {
        using (Stream file = File.OpenRead(path)) return Hash(file);
    }

    static bool ValidHash(string value)
    {
        return value != null && value.Length == 64 &&
            Array.TrueForAll(value.ToCharArray(),c => "0123456789ABCDEF".IndexOf(c)>=0);
    }

    static string VerifyPayload()
    {
        string expected;
        using (var reader = new StreamReader(Embedded("Atlas.Hash"),Encoding.ASCII))
            expected = reader.ReadToEnd();
        using (var exe = new BinaryReader(Embedded("Atlas.Payload")))
        {
            if (exe.ReadUInt16() != 0x5A4D) throw new InvalidDataException("程序格式错误。");
            exe.BaseStream.Position = 60;
            exe.BaseStream.Position = exe.ReadUInt32();
            if (exe.ReadUInt32() != 0x4550) throw new InvalidDataException("程序头错误。");
            exe.BaseStream.Position = 0;
            if (!ValidHash(expected) || Hash(exe.BaseStream) != expected)
                throw new InvalidDataException("安装包完整性校验失败。");
        }
        return expected;
    }

    // Only fixed paths below can be changed. No pathname or command is ever
    // read from a local manifest. A changed file loses its ownership proof.
    static string[] Parse(string manifest)
    {
        string[] fields = manifest.Split('\n');
        if (fields.Length != 3 || fields[0] != Signature || !ValidHash(fields[1]) ||
            !(fields[2]==Missing || ValidHash(fields[2])))
            throw new InvalidDataException("安装清单损坏，已保留现有文件。");
        return fields;
    }

    static bool Regular(string path)
    {
        return File.Exists(path) && (File.GetAttributes(path) & FileAttributes.ReparsePoint)==0;
    }

    static bool Owned(string path,string old)
    {
        return ValidHash(old) && Regular(path) && HashFile(path)==old;
    }

    // Stage changes beside their destination, including redirected desktops.
    // On a failed install restore only files touched by this transaction.
    sealed class Changes : IDisposable
    {
        readonly List<Action> undo = new List<Action>();
        readonly List<string> backups = new List<string>();

        public string Set(string path,string old,Action<string> writer)
        {
            bool existing = File.Exists(path);
            if (existing && !Owned(path,old))
                throw new IOException("无法确认文件归属，已停止更改。\n" + path);
            string tmp = Path.Combine(Path.GetDirectoryName(path),
                ".atlas-" + Guid.NewGuid().ToString("N"));
            string backup = tmp + ".bak";
            string stage = tmp + (path.EndsWith(".lnk") ? ".lnk" : ".tmp");
            string digest = Missing;
            try
            {
                if (writer!=null)
                {
                    writer(stage);
                    digest = HashFile(stage);
                }
                if (existing)
                {
                    File.Move(path,backup);
                    backups.Add(backup);
                    undo.Add(delegate { File.Move(backup,path); });
                }
                if (writer!=null)
                {
                    File.Move(stage,path);
                    undo.Add(delegate { if (Owned(path,digest)) File.Delete(path); });
                }
                return digest;
            }
            finally { if (File.Exists(stage)) File.Delete(stage); }
        }

        public void Commit()
        {
            undo.Clear();
            foreach (string file in backups) File.Delete(file);
        }

        public void Dispose()
        {
            for (int i=undo.Count-1;i>=0;i--)
                try { undo[i](); } catch (IOException) { }
        }
    }

    sealed class Installation
    {
        public readonly string Folder;
        readonly string program,manifest;

        public Installation()
        {
            string baseDir=Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            if (String.IsNullOrEmpty(baseDir)) throw new IOException("无法定位用户应用目录。");
            Folder=Path.Combine(baseDir,"AtlasEvoDemo");
            program=Path.Combine(Folder,ProgramName);
            manifest=Path.Combine(Folder,".atlas-evo-demo-install-v1");
        }

        public bool Installed { get { return Regular(manifest); } }

        void Shortcut(string path)
        {
            dynamic shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell",true));
            dynamic link = shell.CreateShortcut(path);
            link.TargetPath = program;
            link.Arguments = DemoArguments;
            link.WorkingDirectory = Folder;
            link.IconLocation = program + ",0";
            link.Description = Title;
            link.Save();
        }

        string DesktopLink(Changes edit,string old,bool enabled)
        {
            if (!enabled && old==Missing) return Missing;
            string baseDir = Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory, enabled ?
                Environment.SpecialFolderOption.Create : Environment.SpecialFolderOption.None);
            if (String.IsNullOrEmpty(baseDir) || !Directory.Exists(baseDir))
            {
                if (enabled) throw new IOException("无法定位快捷方式目录。");
                return Missing;
            }
            string file=Path.Combine(baseDir,LinkName);
            if (!enabled && !Owned(file,old)) return Missing;
            return edit.Set(file,old,enabled ? new Action<string>(Shortcut) : null);
        }

        public void Apply(bool remove,bool desktop,bool keepLink=false)
        {
            if (Directory.Exists(Folder) && (File.GetAttributes(Folder)&FileAttributes.ReparsePoint)!=0)
                throw new IOException("安装目录是重定向链接，请检查目录后重试。");
            if (remove && !Installed) throw new IOException("未找到安装清单。");
            string id = Installed ? HashFile(manifest) : Missing;
            string[] old = Installed ? Parse(File.ReadAllText(manifest)) :
                new string[]{Signature,Missing,Missing};
            if (keepLink && (remove || !Installed || !Owned(program,old[1])))
                throw new IOException("无法核对旧版本。");
            if (Installed && Regular(program))
            {
                // Check for a running or locked program before staging any edits.
                using (File.Open(program,FileMode.Open,FileAccess.ReadWrite,FileShare.None)) { }
            }
            string expected = remove ? Missing : VerifyPayload();
            if (!remove) Directory.CreateDirectory(Folder);
            using (Changes edit = new Changes())
            {
                if (!remove)
                {
                    string actual=edit.Set(program,old[1],delegate(string stage) {
                        using (Stream src=Embedded("Atlas.Payload"))
                        using (Stream dst=new FileStream(stage,FileMode.CreateNew,FileAccess.Write))
                            src.CopyTo(dst);
                    });
                    if (actual!=expected) throw new IOException("程序写入校验失败。");
                }
                else edit.Set(program,old[1],null);
                string desk = keepLink?old[2]:DesktopLink(edit,old[2],!remove && desktop);
                if (remove) edit.Set(manifest,id,null);
                else edit.Set(manifest,id,delegate(string path) {
                    File.WriteAllText(path,String.Join("\n",Signature,expected,desk),Encoding.ASCII);
                });
                edit.Commit();
            }
            // Keep the installation folder and all personal files, including local13/.
        }
    }

    sealed class Wizard : Form
    {
        readonly Installation app;
        readonly CheckBox desktop=new CheckBox();
        readonly Button install=new Button(),remove=new Button(),close=new Button();
        readonly Button launch=new Button();
        readonly Label status=new Label();
        bool busy;
        static readonly Color Ink=Color.FromArgb(23,44,66),Muted=Color.FromArgb(57,81,105);
        static readonly Color Teal=Color.FromArgb(0,104,89);
        Label TextAt(string text,int x,int y,int width,int height,float pt,bool bold)
        {
            Label label=new Label {Text=text,Bounds=new Rectangle(x,y,width,height),
                Font=new Font(Font.FontFamily,pt,bold?FontStyle.Bold:FontStyle.Regular),
                ForeColor=bold?Ink:Muted,UseMnemonic=false};
            Controls.Add(label);
            return label;
        }
        void AddButton(Button b,string text,int x,int y,int width,bool primary)
        {
            b.SetBounds(x,y,width,40);
            b.Text=text;
            b.FlatStyle=FlatStyle.Flat;
            b.FlatAppearance.BorderSize=0;
            b.BackColor=primary?Teal:Color.FromArgb(229,237,244);
            b.ForeColor=primary?Color.White:Ink;
            b.Cursor=Cursors.Hand;
            Controls.Add(b);
        }
        public Wizard(Installation target)
        {
            app=target;
            SuspendLayout();
            AutoScaleDimensions=new SizeF(96,96);
            AutoScaleMode=AutoScaleMode.Dpi;
            Font=new Font("Microsoft YaHei UI",10f);
            Text=Title+"  ·  安装与卸载";
            Icon=Icon.ExtractAssociatedIcon(Application.ExecutablePath);
            ClientSize=new Size(634,366);
            FormBorderStyle=FormBorderStyle.FixedDialog;
            MaximizeBox=false;
            StartPosition=FormStartPosition.CenterScreen;
            BackColor=Color.White;
            ForeColor=Ink;
            TextAt("ATLAS    /    EVO       0.16.2",28,22,565,26,11,true).ForeColor=Teal;
            TextAt("离线驾驶演示",26,50,576,46,20,true);
            TextAt("在合成赛道上观察车辆如何转向、入弯减速和出弯加速。",29,103,582,26,9.5f,false);
            TextAt("安装位置（仅当前账户）",29,136,560,26,10,true);
            TextAt(app.Folder,29,164,575,42,9.5f,false);
            desktop.Text="创建「Atlas EVO 离线演示」桌面快捷方式";
            desktop.Checked=true;
            desktop.SetBounds(30,210,560,26);
            Controls.Add(desktop);
            status.SetBounds(29,252,582,46);
            status.ForeColor=Muted;
            status.Text=app.Installed?"已安装离线演示。更新或卸载前，请先关闭演示窗口。":
                "演示单独安装，不会修改已有的 Atlas。";
            Controls.Add(status);
            AddButton(remove,"卸载",30,302,88,false);
            AddButton(close,"关闭",362,302,103,false);
            AddButton(install,app.Installed?"更新安装":"安装",475,302,129,true);
            AddButton(launch,"打开演示",475,302,129,true);
            launch.Visible=false;
            install.Click+=delegate { Apply(false); };
            remove.Click+=delegate { Apply(true); };
            launch.Click+=delegate { Launch(); };
            close.Click+=delegate { Close(); };
            FormClosing+=delegate(object sender,FormClosingEventArgs e) { if (busy) e.Cancel=true; };
            CancelButton=close;
            Shown+=delegate { RefreshButtons(); };
            RefreshButtons();
            ResumeLayout(true);
        }
        void RefreshButtons() {
            close.Enabled=install.Enabled=launch.Enabled=!busy;
            desktop.Enabled=!busy && (!Visible || install.Visible);
            remove.Enabled=!busy && app.Installed;
            remove.BackColor=remove.Enabled?Color.FromArgb(224,237,242):Color.FromArgb(243,245,247);
            remove.ForeColor=remove.Enabled?Ink:Color.FromArgb(134,147,159);
            remove.Cursor=remove.Enabled?Cursors.Hand:Cursors.Default;
        }
        string CheckedProgram() {
            string path=Path.Combine(app.Folder,ProgramName);
            if(!Regular(path) || HashFile(path)!=VerifyPayload()) throw new IOException("程序文件校验失败。");
            return path;
        }
        void Launch() {
            if (busy || !app.Installed) return;
            try {
                System.Diagnostics.Process.Start(new System.Diagnostics.ProcessStartInfo(CheckedProgram()) {
                    Arguments=DemoArguments,
                    UseShellExecute=false, WorkingDirectory=app.Folder
                });
                Close();
            } catch(Exception err) {
                MessageBox.Show(this,err.Message,Title,MessageBoxButtons.OK,MessageBoxIcon.Warning);
            }
        }
        void Apply(bool uninstall) {
            if (busy) return;
            if (uninstall && MessageBox.Show(this,
                "卸载离线演示及本安装器创建且未被修改的快捷方式？\n其他文件将保留。",Title,
                MessageBoxButtons.YesNo,MessageBoxIcon.Question,MessageBoxDefaultButton.Button2)!=DialogResult.Yes)
                return;
            bool desk=desktop.Checked;
            Run(uninstall?"正在移除程序…":"正在校验并安装程序…",delegate {
                app.Apply(uninstall,desk);
                return uninstall?"离线演示已卸载。其他文件已保留。":
                       "安装完成。点击「打开演示」即可查看合成赛道。";
            },delegate {
                install.Visible=remove.Visible=false;
                launch.Visible=!uninstall;
                close.Text="完成";
            });
        }
        void Run(string message,Func<string> job,Action complete) {
            busy=true;
            RefreshButtons();
            status.Text=message;
            Thread worker=new Thread(delegate() {
                string result=null, error=null;
                try { result=job(); }
                catch(Exception e) { error=e.Message; }
                BeginInvoke(new Action(delegate {
                    busy=false;
                    if(error==null) {
                        if(complete!=null) complete();
                        status.Text=result;
                    } else {
                        status.Text="本次操作未完成。";
                        MessageBox.Show(this,error,Title,MessageBoxButtons.OK,MessageBoxIcon.Warning);
                    }
                    RefreshButtons();
                }));
            });
            worker.SetApartmentState(ApartmentState.STA);
            worker.Start();
        }
    }
}
