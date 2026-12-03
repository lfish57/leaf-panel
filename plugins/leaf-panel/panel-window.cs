public static class LeafPanelWindow {
    private delegate bool WindowVisitor(System.IntPtr window, System.IntPtr unused);
    [System.Runtime.InteropServices.DllImport("user32")] private static extern bool EnumWindows(WindowVisitor visit, System.IntPtr unused);
    [System.Runtime.InteropServices.DllImport("user32")] private static extern uint GetWindowThreadProcessId(System.IntPtr window, out int pid);
    [System.Runtime.InteropServices.DllImport("user32", CharSet=System.Runtime.InteropServices.CharSet.Unicode)]
    private static extern int GetWindowText(System.IntPtr window, System.Text.StringBuilder title, int count);
    [System.Runtime.InteropServices.DllImport("user32")] public static extern bool IsWindow(System.IntPtr window);
    [System.Runtime.InteropServices.DllImport("user32")] private static extern bool IsWindowVisible(System.IntPtr window);
    [System.Runtime.InteropServices.DllImport("user32")] private static extern bool IsIconic(System.IntPtr window);
    [System.Runtime.InteropServices.DllImport("user32")] private static extern int GetWindowLong(System.IntPtr window,int index);
    [System.Runtime.InteropServices.DllImport("user32",SetLastError=true)] private static extern int SetWindowLong(System.IntPtr window,int index,int style);
    [System.Runtime.InteropServices.DllImport("user32")] private static extern bool ShowWindow(System.IntPtr window,int mode);
    [System.Runtime.InteropServices.DllImport("user32",SetLastError=true)] private static extern bool SetWindowPos(System.IntPtr window,System.IntPtr after,int x,int y,int w,int h,uint flags);

    public static System.IntPtr Find(int processId) {
        var found=System.IntPtr.Zero;
        EnumWindows(delegate(System.IntPtr window,System.IntPtr unused) {
            int pid;
            GetWindowThreadProcessId(window,out pid);
            if(pid!=processId)return true;
            var title=new System.Text.StringBuilder(256);
            GetWindowText(window,title,title.Capacity);
            if(title.ToString()!="叶笺 · 聊天记录")return true;
            found=window;return false;
        },System.IntPtr.Zero);
        return found;
    }
    public static void Configure(System.IntPtr window) {
        const int exStyle=-20, toolWindow=0x80, appWindow=0x40000, topmost=8;
        int old=GetWindowLong(window,exStyle);
        if((old & (toolWindow|appWindow|topmost))==toolWindow)return;
        bool visible=IsWindowVisible(window), minimized=IsIconic(window);
        if(visible)ShowWindow(window,0);
        try {
            if(SetWindowLong(window,exStyle,(old|toolWindow)&~appWindow)==0 &&
               System.Runtime.InteropServices.Marshal.GetLastWin32Error()!=0)
                throw new System.ComponentModel.Win32Exception();
            // HWND_NOTOPMOST, keep position and size, refresh the non-client frame.
            if(!SetWindowPos(window,new System.IntPtr(-2),0,0,0,0,0x33))
                throw new System.ComponentModel.Win32Exception();
        } finally {
            if(visible && !minimized)ShowWindow(window,8);
        }
    }
}
