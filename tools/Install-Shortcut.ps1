<#
.SYNOPSIS
    Create the Meridian shortcut, ready to pin to the taskbar.

.DESCRIPTION
    Writes a .lnk that launches the desktop app through pythonw.exe - not
    through RunFinalTerminal.bat, which would flash a console window and file the
    taskbar button under cmd.exe.

    The shortcut carries System.AppUserModel.ID = "FinalTerminal.Terminal", the
    same identity finalterminal/desktop/branding.py gives the process at startup.
    Without it Windows treats the pinned shortcut and the running window as
    two different things: you click the pinned icon and a *second* taskbar
    button appears beside it. Setting that property needs IPropertyStore,
    which is why this is PowerShell with a little COM interop rather than
    three lines of WScript.Shell.

    Pinning itself cannot be scripted: Microsoft removed the "Pin to
    taskbar" verb in Windows 10 1709 and it has not come back. This creates
    the shortcut and says where it is; you right-click it once.

.PARAMETER PythonW
    pythonw.exe to launch. Defaults to the venv RunFinalTerminal.bat expects.

.PARAMETER Project
    The repository root. Defaults to this script's parent.

.PARAMETER Desktop
    Also drop a copy on the Desktop.
#>
[CmdletBinding()]
param(
    [string] $PythonW,
    [string] $Project,
    [switch] $Desktop
)

$ErrorActionPreference = 'Stop'

if (-not $Project) { $Project = Split-Path -Parent $PSScriptRoot }
$Project = (Resolve-Path $Project).Path

if (-not $PythonW) {
    $candidates = @(
        (Join-Path $Project '.venv\Scripts\pythonw.exe'),
        (Join-Path $env:USERPROFILE '.finalterminal\venv\Scripts\pythonw.exe'),
        (Join-Path $env:LOCALAPPDATA 'Python\pythoncore-3.14-64\pythonw.exe')
    )
    $PythonW = $candidates | Where-Object { Test-Path $_ } | Select-Object -First 1
}
if (-not $PythonW -or -not (Test-Path $PythonW)) {
    throw "No pythonw.exe found. Pass -PythonW <path>."
}
$PythonW = (Resolve-Path $PythonW).Path

$icon = Join-Path $Project 'finalterminal\desktop\assets\meridian.ico'
if (-not (Test-Path $icon)) {
    throw "Icon missing: $icon  (run: python finalterminal\desktop\assets\make_icons.py)"
}

$appId = 'WSIResources.Meridian'

$cs = @"
using System;
using System.Runtime.InteropServices;
using System.Text;

namespace FinalTerminal {

[ComImport, Guid("000214F9-0000-0000-C000-000000000046"),
 InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
public interface IShellLinkW {
    void GetPath([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder f, int cch, IntPtr fd, uint flags);
    void GetIDList(out IntPtr ppidl);
    void SetIDList(IntPtr pidl);
    void GetDescription([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder n, int cch);
    void SetDescription([MarshalAs(UnmanagedType.LPWStr)] string n);
    void GetWorkingDirectory([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder d, int cch);
    void SetWorkingDirectory([MarshalAs(UnmanagedType.LPWStr)] string d);
    void GetArguments([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder a, int cch);
    void SetArguments([MarshalAs(UnmanagedType.LPWStr)] string a);
    void GetHotkey(out short k);
    void SetHotkey(short k);
    void GetShowCmd(out int c);
    void SetShowCmd(int c);
    void GetIconLocation([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder p, int cch, out int i);
    void SetIconLocation([MarshalAs(UnmanagedType.LPWStr)] string p, int i);
    void SetRelativePath([MarshalAs(UnmanagedType.LPWStr)] string p, uint r);
    void Resolve(IntPtr hwnd, uint flags);
    void SetPath([MarshalAs(UnmanagedType.LPWStr)] string f);
}

[ComImport, Guid("0000010b-0000-0000-C000-000000000046"),
 InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
public interface IPersistFile {
    void GetClassID(out Guid id);
    [PreserveSig] int IsDirty();
    void Load([MarshalAs(UnmanagedType.LPWStr)] string f, uint mode);
    void Save([MarshalAs(UnmanagedType.LPWStr)] string f, [MarshalAs(UnmanagedType.Bool)] bool remember);
    void SaveCompleted([MarshalAs(UnmanagedType.LPWStr)] string f);
    void GetCurFile([MarshalAs(UnmanagedType.LPWStr)] out string f);
}

[StructLayout(LayoutKind.Sequential, Pack = 4)]
public struct PropertyKey {
    public Guid fmtid;
    public uint pid;
    public PropertyKey(Guid g, uint p) { fmtid = g; pid = p; }
}

[ComImport, Guid("886d8eeb-8cf2-4446-8d02-cdba1dbdcf99"),
 InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
public interface IPropertyStore {
    void GetCount(out uint c);
    void GetAt(uint i, out PropertyKey key);
    void GetValue(ref PropertyKey key, IntPtr pv);
    void SetValue(ref PropertyKey key, IntPtr pv);
    void Commit();
}

[ComImport, Guid("00021401-0000-0000-C000-000000000046")]
public class ShellLink { }

public static class Lnk {
    // System.AppUserModel.ID
    static readonly Guid AppUserModel = new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3");
    const short VT_LPWSTR = 31;

    [DllImport("ole32.dll")]
    static extern int PropVariantClear(IntPtr pvar);

    public static void Create(string path, string target, string args,
                              string workdir, string icon, string desc,
                              string appId) {
        var link = (IShellLinkW)new ShellLink();
        link.SetPath(target);
        link.SetArguments(args);
        link.SetWorkingDirectory(workdir);
        link.SetIconLocation(icon, 0);
        link.SetDescription(desc);

        var store = (IPropertyStore)link;
        var key = new PropertyKey(AppUserModel, 5);
        // PROPVARIANT is 16 bytes on x86 and 24 on x64; 32 is safely over.
        IntPtr pv = Marshal.AllocCoTaskMem(32);
        try {
            for (int i = 0; i < 32; i++) Marshal.WriteByte(pv, i, 0);
            // PROPVARIANT by hand: propsys.dll does not export
            // InitPropVariantFromString by name on every Windows build.
            // vt sits at offset 0 and the union at offset 8. The string is
            // CoTaskMem-allocated, so PropVariantClear frees it.
            Marshal.WriteInt16(pv, 0, VT_LPWSTR);
            Marshal.WriteIntPtr(pv, 8, Marshal.StringToCoTaskMemUni(appId));
            store.SetValue(ref key, pv);
            store.Commit();
        } finally {
            PropVariantClear(pv);
            Marshal.FreeCoTaskMem(pv);
        }

        ((IPersistFile)link).Save(path, true);
        Marshal.ReleaseComObject(link);
    }

    public static string ReadAppId(string path) {
        var link = (IShellLinkW)new ShellLink();
        ((IPersistFile)link).Load(path, 0);
        var store = (IPropertyStore)link;
        var key = new PropertyKey(AppUserModel, 5);
        IntPtr pv = Marshal.AllocCoTaskMem(32);
        try {
            for (int i = 0; i < 32; i++) Marshal.WriteByte(pv, i, 0);
            store.GetValue(ref key, pv);
            short vt = Marshal.ReadInt16(pv);
            if (vt != VT_LPWSTR) { return "(none, vt=" + vt + ")"; }
            IntPtr s = Marshal.ReadIntPtr(pv, 8);
            return Marshal.PtrToStringUni(s);
        } finally {
            PropVariantClear(pv);
            Marshal.FreeCoTaskMem(pv);
            Marshal.ReleaseComObject(link);
        }
    }
}
}
"@

if (-not ('FinalTerminal.Lnk' -as [type])) { Add-Type -TypeDefinition $cs -ErrorAction Stop }

$targets = @(Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Meridian.lnk')
if ($Desktop) {
    $targets += (Join-Path ([Environment]::GetFolderPath('Desktop')) 'Meridian.lnk')
}

foreach ($lnk in $targets) {
    $dir = Split-Path -Parent $lnk
    if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
    [FinalTerminal.Lnk]::Create($lnk, $PythonW, '-m finalterminal gui', $Project, $icon,
                           'Meridian - commodity & markets terminal, by WSI Resources', $appId)
    $readBack = [FinalTerminal.Lnk]::ReadAppId($lnk)
    Write-Host ""
    Write-Host "  created  $lnk"
    Write-Host "  target   $PythonW -m finalterminal gui"
    Write-Host "  start in $Project"
    Write-Host "  icon     $icon"
    if ($readBack -eq $appId) {
        Write-Host "  app id   $readBack" -ForegroundColor Green
    } else {
        Write-Host "  app id   $readBack  (expected $appId)" -ForegroundColor Red
    }
}

Write-Host ""
Write-Host "  To pin it: open Start, type Meridian, right-click the result" -ForegroundColor Cyan
Write-Host "  and choose 'Pin to taskbar'." -ForegroundColor Cyan
Write-Host "  Windows removed the scriptable pin verb in 10 1709, so that" -ForegroundColor DarkGray
Write-Host "  single click is the one step a script cannot do for you." -ForegroundColor DarkGray
Write-Host ""
