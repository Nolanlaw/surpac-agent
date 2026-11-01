// Owned-desktop UI Automation patterns. No physical input or foreground APIs.
using System;
using System.Collections;
using System.Collections.Generic;
using System.IO;
using System.Drawing;
using System.Drawing.Imaging;
using System.Linq;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Web.Script.Serialization;
using System.Windows.Automation;

internal static class ModuleUiaWorker {
    [DllImport("user32.dll", CharSet=CharSet.Unicode, SetLastError=true)]
    static extern IntPtr OpenDesktop(string name, uint flags, bool inherit, uint access);
    [DllImport("user32.dll", SetLastError=true)] static extern bool SetThreadDesktop(IntPtr value);
    [DllImport("user32.dll")] static extern bool CloseDesktop(IntPtr value);
    [DllImport("user32.dll")] static extern IntPtr OpenInputDesktop(uint flags, bool inherit, uint access);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)] static extern bool GetUserObjectInformation(IntPtr value, int index, StringBuilder buffer, int size, out uint needed);
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr hwnd, out uint pid);
    [DllImport("user32.dll")] static extern bool PrintWindow(IntPtr hwnd, IntPtr dc, uint flags);
    [StructLayout(LayoutKind.Sequential)] struct Rect { public int Left,Top,Right,Bottom; }
    [DllImport("user32.dll")] static extern bool GetWindowRect(IntPtr hwnd, out Rect rect);
    static JavaScriptSerializer json = new JavaScriptSerializer { MaxJsonLength=4*1024*1024, RecursionLimit=64 };
    static TreeWalker walker;
    static Dictionary<string,object> Map(params object[] values) {
        var result=new Dictionary<string,object>();
        for(int i=0;i<values.Length;i+=2)result[(string)values[i]]=values[i+1];
        return result;
    }
    static string Text(object value) { return value == null ? "" : Convert.ToString(value); }
    static string Bounded(string value) { return value == null ? "" : value.Length>1024?value.Substring(0,1024):value; }
    static object[] ArrayValues(object value) {
        var array=value as IEnumerable;
        if(array==null || value is string)throw new InvalidOperationException("Expected an observed array");
        return array.Cast<object>().ToArray();
    }
    static bool Pattern(AutomationElement element, AutomationPattern pattern, out object value) {
        return element.TryGetCurrentPattern(pattern,out value);
    }
    static Dictionary<string,object> Node(AutomationElement element, int[] path) {
        var current=element.Current; object pattern;
        var actions=new List<string>();
        if(Pattern(element,InvokePattern.Pattern,out pattern) || Pattern(element,TogglePattern.Pattern,out pattern)
                || Pattern(element,SelectionItemPattern.Pattern,out pattern))actions.Add("click");
        if(Pattern(element,ExpandCollapsePattern.Pattern,out pattern)) {
            actions.Add("expand");actions.Add("collapse");
        }
        var role=current.ControlType.ProgrammaticName.Replace("ControlType.","");
        var roles=new Dictionary<string,string> {{"Window","frame"},{"Button","push button"},{"Edit","text"},
            {"ComboBox","combo box"},{"CheckBox","check box"},{"RadioButton","radio button"},{"List","list"},
            {"ListItem","list item"},{"Text","label"},{"MenuItem","menu item"},{"TabItem","page tab"}};
        if(roles.ContainsKey(role))role=roles[role];
        bool editable=false; string value=null;
        if(!current.IsPassword && Pattern(element,ValuePattern.Pattern,out pattern)) {
            var vp=(ValuePattern)pattern;editable=!vp.Current.IsReadOnly;value=Bounded(vp.Current.Value);
        }
        return Map("path",path,"runtime_id",element.GetRuntimeId(),"name",Bounded(current.Name),
            "role",role,"automation_id",current.AutomationId,"description",Bounded(current.HelpText),
            "class_name",current.ClassName,"enabled",current.IsEnabled,
            "offscreen",current.IsOffscreen,"is_password",current.IsPassword,
            "action",actions.Count>0,"action_names",actions,"text",editable,
            "selection",false,"value",value,"pid",current.ProcessId);
    }
    static void Walk(AutomationElement element, int[] path, List<Dictionary<string,object>> nodes, int limit, int pid) {
        if(nodes.Count>=limit || path.Length>20)return;
        try {
            if(element.Current.ProcessId!=pid)return;
            nodes.Add(Node(element,path));
            var child=walker.GetFirstChild(element);int index=0;
            while(child!=null && nodes.Count<limit && index<600) {
                Walk(child,path.Concat(new[]{index++}).ToArray(),nodes,limit,pid);
                child=walker.GetNextSibling(child);
            }
        } catch(ElementNotAvailableException) { }
    }
    static AutomationElement Resolve(AutomationElement root, object[] path) {
        var current=root;
        foreach(var part in path) {
            int index=Convert.ToInt32(part);
            if(index<0 || index>=600)throw new InvalidOperationException("Invalid observed path");
            current=walker.GetFirstChild(current);
            for(int i=0;i<index && current!=null;i++)current=walker.GetNextSibling(current);
            if(current==null)throw new InvalidOperationException("Observed node no longer exists");
        }
        return current;
    }
    static object Execute(Dictionary<string,object> request) {
        string desktop=Text(request["desktop"]);
        if(!desktop.StartsWith("SurpacNative_") || desktop.IndexOf('\\')>=0)
            throw new InvalidOperationException("Only an owned private desktop is admitted");
        var input=OpenInputDesktop(0,false,1); uint needed;
        if(input==IntPtr.Zero)throw new InvalidOperationException("Input desktop is not established");
        try {
            var name=new StringBuilder(256);
            if(!GetUserObjectInformation(input,2,name,512,out needed) || name.ToString()==desktop)
                throw new InvalidOperationException("Private desktop is the current input desktop or unverified");
        } finally {CloseDesktop(input);}
        var targetDesktop=OpenDesktop(desktop,0,false,0xC7);
        if(targetDesktop==IntPtr.Zero || !SetThreadDesktop(targetDesktop))
            throw new InvalidOperationException("Cannot bind the private helper desktop");
        try {return ExecuteBound(request);} finally {CloseDesktop(targetDesktop);}
    }
    static object ExecuteBound(Dictionary<string,object> request) {
        walker=TreeWalker.RawViewWalker;
        var hwnd=new IntPtr(Convert.ToInt64(request["window_id"]));uint pid;
        GetWindowThreadProcessId(hwnd,out pid);
        int expectedPid=Convert.ToInt32(request["pid"]);
        if(pid!=expectedPid)throw new InvalidOperationException("Window process changed");
        string operation=Text(request["operation"]);
        if(operation=="capture") {
            Rect rect;
            if(!GetWindowRect(hwnd,out rect))throw new InvalidOperationException("Window rectangle unavailable");
            int width=rect.Right-rect.Left,height=rect.Bottom-rect.Top;
            if(width<1 || height<1 || (long)width*height>16000000)throw new InvalidOperationException("Window image exceeds bounds");
            using(var bitmap=new Bitmap(width,height)) {
                using(var graphics=Graphics.FromImage(bitmap)) {
                    var dc=graphics.GetHdc();
                    try {if(!PrintWindow(hwnd,dc,2))throw new InvalidOperationException("PrintWindow failed");}
                    finally {graphics.ReleaseHdc(dc);}
                }
                using(var stream=new MemoryStream()) {
                    bitmap.Save(stream,ImageFormat.Png);
                    return Map("window_id",hwnd.ToInt64(),"png_base64",Convert.ToBase64String(stream.ToArray()));
                }
            }
        }
        var root=AutomationElement.FromHandle(hwnd);
        if(root.Current.ProcessId!=expectedPid)throw new InvalidOperationException("UIA root identity changed");
        if(operation=="observe") {
            var nodes=new List<Dictionary<string,object>>();
            Walk(root,new int[0],nodes,Math.Min(Convert.ToInt32(request["limit"]),600),expectedPid);
            string digest;
            using(var sha=SHA256.Create())digest=BitConverter.ToString(sha.ComputeHash(Encoding.UTF8.GetBytes(json.Serialize(nodes)))).Replace("-","").ToLowerInvariant();
            return Map("window_id",hwnd.ToInt64(),"nodes",nodes,"layout_digest",digest,"truncated",nodes.Count>=Convert.ToInt32(request["limit"]));
        }
        var expected=(Dictionary<string,object>)request["target"];
        var path=ArrayValues(expected["path"]);
        var element=Resolve(root,path);
        var current=Node(element,path.Select(Convert.ToInt32).ToArray());
        var ids=ArrayValues(expected["runtime_id"]).Select(Convert.ToInt32).ToArray();
        if(!element.GetRuntimeId().SequenceEqual(ids) || Text(current["name"])!=Text(expected["name"])
                || Text(current["role"])!=Text(expected["role"]) || element.Current.ProcessId!=expectedPid)
            throw new InvalidOperationException("Observed UIA node identity changed");
        if(!element.Current.IsEnabled || element.Current.IsPassword)
            throw new InvalidOperationException("Disabled or password element refuses mutation");
        object pattern; string before=Text(current["value"]),after="";
        if(operation=="set_text") {
            if(!Pattern(element,ValuePattern.Pattern,out pattern) || ((ValuePattern)pattern).Current.IsReadOnly)
                throw new InvalidOperationException("No editable ValuePattern");
            string text=Text(request["text"]);
            if(text.Length>1023 || text.IndexOf('\0')>=0)throw new InvalidOperationException("Text exceeds native limits");
            if(element.Current.IsKeyboardFocusable)element.SetFocus();
            ((ValuePattern)pattern).SetValue(text);after=((ValuePattern)pattern).Current.Value;
            return Map("api_returned",true,"before",before,"after",after,"requested_text",text,
                "text_readback_exact",after==text,"private_component_focus_only",true);
        }
        if(operation=="close_window") {
            if(path.Length!=0 || !Pattern(root,WindowPattern.Pattern,out pattern))
                throw new InvalidOperationException("Normal close requires an observed root WindowPattern");
            ((WindowPattern)pattern).Close();return Map("api_returned",true,"close_requested",true);
        }
        if(operation!="invoke")throw new InvalidOperationException("Unsupported semantic operation");
        if(element.Current.IsKeyboardFocusable)element.SetFocus();
        string action=request.ContainsKey("action_name")?Text(request["action_name"]):"click";
        if(action=="expand" || action=="collapse") {
            if(!Pattern(element,ExpandCollapsePattern.Pattern,out pattern))throw new InvalidOperationException("No expand/collapse pattern");
            if(action=="expand")((ExpandCollapsePattern)pattern).Expand();else ((ExpandCollapsePattern)pattern).Collapse();
        } else if(action=="click") {
            if(Pattern(element,InvokePattern.Pattern,out pattern))((InvokePattern)pattern).Invoke();
            else if(Pattern(element,TogglePattern.Pattern,out pattern))((TogglePattern)pattern).Toggle();
            else if(Pattern(element,SelectionItemPattern.Pattern,out pattern))((SelectionItemPattern)pattern).Select();
            else throw new InvalidOperationException("No supported action pattern");
        } else throw new InvalidOperationException("Unknown advertised action");
        return Map("api_returned",true,"action",action);
    }
    [MTAThread] public static int Main(string[] args) {
        try {
            var request=json.Deserialize<Dictionary<string,object>>(File.ReadAllText(args[0],Encoding.UTF8));
            var result=Execute(request);
            File.WriteAllText(args[1],json.Serialize(Map("ok",true,"value",result)),new UTF8Encoding(false));
            return 0;
        } catch(Exception error) {
            File.WriteAllText(args[1],json.Serialize(Map("ok",false,"error",error.GetType().Name+": "+error.Message)),new UTF8Encoding(false));
            return 1;
        }
    }
}
