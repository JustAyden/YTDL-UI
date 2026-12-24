// Lets the desktop app start .NET natively on ARM Windows (see ytdlui/netfx_arm64.py).
// Compiled by packaging/build.py with the C# compiler that comes with Windows, so C# 5 only.
using System;
using System.Collections.Generic;
using System.Reflection;
using System.Runtime.InteropServices;

public static class ClrHost
{
    delegate int EntryPoint(IntPtr buffer, int size);

    // Python calls these through bare pointers, so nothing else keeps them alive.
    static readonly List<Delegate> keep = new List<Delegate>();

    // "<address for the function pointer>|<address for an error, 1024 chars>|<assembly>|<type>|<function>"
    public static int Resolve(string request)
    {
        string[] p = request.Split('|');
        try
        {
            Type type = Assembly.LoadFrom(p[2]).GetType(p[3], true);
            Delegate d = Delegate.CreateDelegate(typeof(EntryPoint), type, p[4]);
            keep.Add(d);
            Marshal.WriteIntPtr(new IntPtr(long.Parse(p[0])), Marshal.GetFunctionPointerForDelegate(d));
            return 0;
        }
        catch (Exception e)
        {
            string text = e.ToString();
            char[] chars = (text.Length > 1023 ? text.Substring(0, 1023) : text).ToCharArray();
            Marshal.Copy(chars, 0, new IntPtr(long.Parse(p[1])), chars.Length);
            return 1;
        }
    }
}
