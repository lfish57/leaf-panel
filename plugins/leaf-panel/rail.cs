using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;
using System.Management;
using System.Runtime.InteropServices;
using System.Windows.Automation;
using System.Windows.Forms;

// The helper owns the message loop; the button itself lives in the host's client area.
public sealed class LeafRail : ApplicationContext {
    [DllImport("user32")] static extern IntPtr GetForegroundWindow();
    [DllImport("user32")] static extern bool IsIconic(IntPtr window);
    [DllImport("user32")] static extern bool IsWindow(IntPtr window);
    [DllImport("user32")] static extern bool IsWindowVisible(IntPtr window);
    [DllImport("user32")] static extern uint GetWindowThreadProcessId(IntPtr window,out int pid);
    [DllImport("user32")] static extern bool ShowWindowAsync(IntPtr window,int command);
    [DllImport("user32")] static extern bool SetForegroundWindow(IntPtr window);
    [DllImport("user32")] static extern IntPtr SetThreadDpiAwarenessContext(IntPtr context);
    [DllImport("user32")] static extern IntPtr GetWindowDpiAwarenessContext(IntPtr window);
    [DllImport("user32")] static extern bool ClientToScreen(IntPtr window,ref Point point);
    [DllImport("user32")] static extern bool SetWindowPos(IntPtr window,IntPtr insertAfter,int x,int y,int cx,int cy,uint flags);
    [DllImport("user32",SetLastError=true)] static extern bool SetLayeredWindowAttributes(IntPtr window,uint key,byte opacity,uint flags);
    readonly Timer tick = new Timer();
    RailButton button;
    readonly ToolTip tip = new ToolTip();
    readonly string python, script, profile, url;
    IntPtr host, panel;
    DateTime nextMeasure, nextPanelSearch, nextOpen;
    Rectangle slot;
    bool lit;
    sealed class RailButton : Button {
        readonly IntPtr hostWindow;
        public RailButton(IntPtr host) {
            hostWindow=host; AccessibleName="叶笺"; AccessibleRole=AccessibleRole.PushButton;
            TabStop=false; FlatStyle=FlatStyle.Flat; FlatAppearance.BorderSize=0;
            SetStyle(ControlStyles.Selectable,false);
        }
        protected override CreateParams CreateParams {
            get {
                var p=base.CreateParams; p.Parent=hostWindow;
                p.Style=(p.Style & ~unchecked((int)0x80000000)) | 0x40000000; // WS_CHILD
                p.ExStyle|=0x08080000; // WS_EX_NOACTIVATE | WS_EX_LAYERED, above the composited WebView
                return p;
            }
        }
        protected override void OnHandleCreated(EventArgs e) {
            base.OnHandleCreated(e);
            if(!SetLayeredWindowAttributes(Handle,0,255,2))
                throw new System.ComponentModel.Win32Exception(Marshal.GetLastWin32Error());
        }
        protected override void WndProc(ref Message m) {
            if(m.Msg==0x21){m.Result=new IntPtr(3);return;} // WM_MOUSEACTIVATE: allow click without focus
            base.WndProc(ref m);
        }
        protected override void OnSizeChanged(EventArgs e) {
            base.OnSizeChanged(e);
            using(var ellipse=new GraphicsPath()){
                if(ClientSize.Width<1 || ClientSize.Height<1)return;
                ellipse.AddEllipse(ClientRectangle);
                var previous=Region;Region=new Region(ellipse);if(previous!=null)previous.Dispose();
            }
        }
    }
    public static void Run(string python,string script,string url,string data) {
        SetThreadDpiAwarenessContext(new IntPtr(-4));
        Application.EnableVisualStyles();
        using(var rail=new LeafRail(python,script,url,data)){Application.Run(rail);}
    }
    LeafRail(string exe,string file,string address,string data) {
        python=exe; script=file; url=address; profile=Path.Combine(data,"floating-edge");
        tick.Interval=240; tick.Tick+=(s,e)=>{try {UpdatePosition();} catch {HideButton();nextMeasure=DateTime.MinValue;}}; tick.Start();
    }
    void HideButton(){if(button!=null)button.Hide();}
    void ReleaseButton(){if(button!=null){tip.SetToolTip(button,null);button.Dispose();button=null;}slot=Rectangle.Empty;}
    void PlaceButton(Rectangle target) {
        if(button==null || !button.IsHandleCreated){
            ReleaseButton();
            var previous=SetThreadDpiAwarenessContext(GetWindowDpiAwarenessContext(host));
            try {
                button=new RailButton(host);
                button.Bounds=target;
                button.Paint+=PaintLeaf; button.Click+=(s,e)=>Toggle();
                button.CreateControl();tip.SetToolTip(button,"叶笺 · 打开或收起面板");
            } finally {if(previous!=IntPtr.Zero)SetThreadDpiAwarenessContext(previous);}
        }
        // Recheck stacking when the host lays out its WebView. Translation is handled by Windows.
        SetWindowPos(button.Handle,IntPtr.Zero,target.X,target.Y,target.Width,target.Height,0x0010);
        slot=target;
        if(!button.Visible)button.Show();
    }
    void PaintLeaf(object sender,PaintEventArgs e) {
        var g=e.Graphics; g.SmoothingMode=SmoothingMode.AntiAlias;
        Color bg=lit?Color.FromArgb(218,234,218):Color.FromArgb(236,240,228);
        if(button.ClientRectangle.Contains(button.PointToClient(Cursor.Position))) bg=Color.FromArgb(211,229,208);
        g.Clear(bg);
        g.ScaleTransform(button.ClientSize.Width/32f,button.ClientSize.Height/32f);
        using(var shape=new GraphicsPath()) using(var fill=new SolidBrush(Color.FromArgb(71,112,76)))
        using(var vein=new Pen(bg,1.35f)){
            shape.AddBezier(7,23,5,13,15,7,25,6); shape.AddBezier(25,6,24,18,18,26,7,23);
            g.FillPath(fill,shape);g.DrawBezier(vein,8,23,12,18,17,15,21,11);
        }
    }
    static string ProcessName(IntPtr hwnd) {
        int pid; GetWindowThreadProcessId(hwnd,out pid);
        using(var proc=Process.GetProcessById(pid))return proc.ProcessName;
    }
    IntPtr FindPanel() {
        if(panel!=IntPtr.Zero && IsWindow(panel))return panel;
        panel=IntPtr.Zero;
        if(DateTime.UtcNow<nextPanelSearch)return panel;
        nextPanelSearch=DateTime.UtcNow.AddSeconds(2);
        foreach(var proc in Process.GetProcessesByName("msedge")) using(proc){
            var candidate=LeafPanelWindow.Find(proc.Id);
            if(candidate==IntPtr.Zero)continue;
            using(var q=new ManagementObjectSearcher("SELECT CommandLine FROM Win32_Process WHERE ProcessId="+proc.Id))
            using(var rows=q.Get()) foreach(ManagementObject row in rows) using(row){
                string line=Convert.ToString(row["CommandLine"]);
                if(line.IndexOf(profile,StringComparison.OrdinalIgnoreCase)>=0 && line.Contains("--app="+url+"/")){
                    panel=candidate;return panel;
                }
            }
        }
        return panel;
    }
    void Toggle() {
        var hwnd=FindPanel();
        if(hwnd!=IntPtr.Zero){
            bool open=IsWindowVisible(hwnd)&&!IsIconic(hwnd);
            ShowWindowAsync(hwnd,open?0:9);
            SetForegroundWindow(open?host:hwnd);
        }else if(DateTime.UtcNow>=nextOpen){
            nextOpen=DateTime.UtcNow.AddSeconds(3);
            Process.Start(new ProcessStartInfo(python,"\""+script+"\" open"){UseShellExecute=false,CreateNoWindow=true});
        }
    }
    static Rectangle Measure(IntPtr hwnd,Point origin) {
        var doc=AutomationElement.FromHandle(hwnd);
        var nav=doc.FindFirst(TreeScope.Descendants,new OrCondition(
            new PropertyCondition(AutomationElement.NameProperty,"App navigation"),
            new PropertyCondition(AutomationElement.NameProperty,"应用导航")));
        if(nav==null || nav.Current.IsOffscreen)return TitleSlot(doc,origin);
        var region=nav.Current.BoundingRectangle;
        var buttons=nav.FindAll(TreeScope.Descendants,new PropertyCondition(AutomationElement.ControlTypeProperty,ControlType.Button));
        var positions=new List<System.Windows.Rect>();
        foreach(AutomationElement b in buttons){
            var r=b.Current.BoundingRectangle;
            if(!r.IsEmpty && r.Width>10 && r.Height>10 && r.Left>=region.Left-1 && r.Right<=region.Right+1)positions.Add(r);
        }
        positions.Sort((a,b)=>a.Top.CompareTo(b.Top));
        // Place one row into the free space after navigation, before the account controls.
        for(int i=1;i<positions.Count;i++){
            var prev=positions[i-1];var next=positions[i];
            if(next.Top-prev.Bottom<prev.Height*1.22)continue;
            int side=(int)Math.Round(prev.Height*.74);
            return new Rectangle((int)Math.Round(prev.Left+(prev.Width-side)/2)-origin.X,
                (int)Math.Round(prev.Bottom+prev.Height*.22+(prev.Height-side)/2)-origin.Y,side,side);
        }
        return TitleSlot(doc,origin);
    }
    static Rectangle TitleSlot(AutomationElement doc,Point origin) {
        var menu=doc.FindFirst(TreeScope.Descendants,new PropertyCondition(
            AutomationElement.ControlTypeProperty,ControlType.MenuBar));
        if(menu==null || menu.Current.IsOffscreen)return Rectangle.Empty;
        var r=menu.Current.BoundingRectangle;
        var frame=doc.Current.BoundingRectangle;
        if(r.IsEmpty || r.Height<12 || r.Top>frame.Top+r.Height*2 || r.Right+r.Height*7>frame.Right)
            return Rectangle.Empty;
        int side=(int)Math.Round(r.Height*.86);
        return new Rectangle((int)Math.Round(r.Right+r.Height*.35)-origin.X,
            (int)Math.Round(r.Top+(r.Height-side)/2)-origin.Y,side,side);
    }
    void UpdatePosition() {
        var front=GetForegroundWindow();
        if(front==IntPtr.Zero){return;}
        var name=ProcessName(front);
        if(name.Equals("ChatGPT",StringComparison.OrdinalIgnoreCase)||name.Equals("Codex",StringComparison.OrdinalIgnoreCase)){
            if(host!=front){ReleaseButton();host=front;nextMeasure=DateTime.MinValue;}
        }
        if(host==IntPtr.Zero)return;
        if(!IsWindow(host)){ReleaseButton();host=IntPtr.Zero;return;}
        if(IsIconic(host) || !IsWindowVisible(host))return;
        if(DateTime.UtcNow>=nextMeasure){
            var origin=Point.Empty;var after=Point.Empty;
            if(!ClientToScreen(host,ref origin))return;
            var target=Measure(host,origin);
            if(!ClientToScreen(host,ref after) || origin!=after)return;
            if(target.IsEmpty){HideButton();slot=Rectangle.Empty;}
            else PlaceButton(target);
            nextMeasure=DateTime.UtcNow.AddSeconds(2);
        }
        if(slot.IsEmpty || button==null)return;
        var hwnd=FindPanel();
        bool open=hwnd!=IntPtr.Zero&&IsWindowVisible(hwnd)&&!IsIconic(hwnd);
        if(open!=lit){lit=open;button.Invalidate();}
    }
    protected override void Dispose(bool disposing){if(disposing){tick.Dispose();ReleaseButton();tip.Dispose();}base.Dispose(disposing);}
}
