# 프로그램이나 폴더의 아이콘을 256픽셀 PNG 로 뽑는다. 투명 배경을 살린다.
# 대시보드 서버가 빠른 실행 항목을 더할 때 짧게 불러 쓴다.
#   powershell -NoProfile -ExecutionPolicy Bypass -File extract_icon.ps1 -Target <경로> -Out <png경로>
param(
  [Parameter(Mandatory = $true)] [string]$Target,
  [Parameter(Mandatory = $true)] [string]$Out
)
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Drawing

$code = @'
using System;
using System.Runtime.InteropServices;
public static class IconGrab {
  [DllImport("shell32.dll", CharSet = CharSet.Unicode)]
  public static extern int SHDefExtractIcon(string file, int index, uint flags, out IntPtr large, out IntPtr small, uint size);
  [ComImport, Guid("bcc18b79-ba16-442f-80c4-8a59c30c463b"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
  interface IShellItemImageFactory { void GetImage(SIZE size, int flags, out IntPtr phbm); }
  [StructLayout(LayoutKind.Sequential)] struct SIZE { public int cx; public int cy; }
  [DllImport("shell32.dll", CharSet = CharSet.Unicode, PreserveSig = false)]
  static extern void SHCreateItemFromParsingName(string path, IntPtr bc, ref Guid riid, [MarshalAs(UnmanagedType.Interface)] out object v);
  public static IntPtr Thumb(string path, int px) {
    Guid iid = new Guid("bcc18b79-ba16-442f-80c4-8a59c30c463b");
    object o; SHCreateItemFromParsingName(path, IntPtr.Zero, ref iid, out o);
    SIZE s; s.cx = px; s.cy = px;
    IntPtr hbm; ((IShellItemImageFactory)o).GetImage(s, 0x4, out hbm);
    return hbm;
  }
  [DllImport("user32.dll")] public static extern bool DestroyIcon(IntPtr h);

  [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
  struct SHFILEINFO { public IntPtr hIcon; public int iIcon; public uint dwAttributes;
    [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 260)] public string szDisplayName;
    [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 80)] public string szTypeName; }
  [DllImport("shell32.dll", CharSet = CharSet.Unicode)]
  static extern IntPtr SHGetFileInfo(string path, uint attrs, ref SHFILEINFO psfi, uint cb, uint flags);
  [DllImport("shell32.dll")] static extern int SHGetImageList(int which, ref Guid riid, out IntPtr himl);
  [DllImport("comctl32.dll")] static extern IntPtr ImageList_GetIcon(IntPtr himl, int i, int flags);
  // 탐색기가 쓰는 가장 큰 아이콘(256). 투명 배경이 그대로 남는다.
  public static IntPtr Jumbo(string path) {
    SHFILEINFO fi = new SHFILEINFO();
    if (SHGetFileInfo(path, 0, ref fi, (uint)Marshal.SizeOf(typeof(SHFILEINFO)), 0x4000) == IntPtr.Zero) return IntPtr.Zero;
    Guid iid = new Guid("46EB5926-582E-4017-9FDF-E8998DAA0950");
    IntPtr himl;
    if (SHGetImageList(4, ref iid, out himl) != 0) return IntPtr.Zero;
    return ImageList_GetIcon(himl, fi.iIcon, 0);
  }
}
'@
Add-Type -TypeDefinition $code -ReferencedAssemblies System.Drawing

# 바로가기(.lnk)는 지정된 아이콘이 따로 있으면 그것을 쓴다.
$src = $Target
$index = 0
if ([System.IO.Path]::GetExtension($Target) -eq ".lnk") {
  $sh = New-Object -ComObject WScript.Shell
  $sc = $sh.CreateShortcut($Target)
  if ($sc.IconLocation -and $sc.IconLocation -notmatch '^\s*,') {
    $parts = $sc.IconLocation -split ',(?=[-0-9]+$)'
    if ($parts[0] -and (Test-Path $parts[0])) { $src = $parts[0]; if ($parts.Count -gt 1) { $index = [int]$parts[1] } }
  } elseif ($sc.TargetPath -and (Test-Path $sc.TargetPath)) {
    $src = $sc.TargetPath
  }
}

$bmp = $null
if (-not (Test-Path $src -PathType Container)) {
  $lg = [IntPtr]::Zero; $sm = [IntPtr]::Zero
  $r = [IconGrab]::SHDefExtractIcon($src, $index, 0, [ref]$lg, [ref]$sm, 256)
  if ($r -eq 0 -and $lg -ne [IntPtr]::Zero) {
    $ic = [System.Drawing.Icon]::FromHandle($lg)
    $bmp = $ic.ToBitmap()
    $ic.Dispose(); [IconGrab]::DestroyIcon($lg) | Out-Null
    if ($sm -ne [IntPtr]::Zero) { [IconGrab]::DestroyIcon($sm) | Out-Null }
  }
}
if ($null -eq $bmp) {
  # 폴더이거나 아이콘을 못 뽑았을 때. 탐색기가 쓰는 큰 아이콘을 가져온다.
  $h = [IconGrab]::Jumbo($src)
  if ($h -ne [IntPtr]::Zero) {
    $ic = [System.Drawing.Icon]::FromHandle($h)
    $bmp = $ic.ToBitmap()
    $ic.Dispose(); [IconGrab]::DestroyIcon($h) | Out-Null
  }
}
if ($null -eq $bmp) {
  # 그래도 안 되면 미리보기 그림이라도 쓴다. 투명은 살지 않는다.
  $hb = [IconGrab]::Thumb($src, 256)
  $bmp = [System.Drawing.Image]::FromHbitmap($hb)
}
# 띠에는 30픽셀로 그린다. 96이면 고해상도 화면에서도 넉넉하다. 파일을 가볍게 둔다.
if ($bmp.Width -gt 96) {
  $small = New-Object System.Drawing.Bitmap 96, 96
  $g = [System.Drawing.Graphics]::FromImage($small)
  $g.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
  $g.PixelOffsetMode = [System.Drawing.Drawing2D.PixelOffsetMode]::HighQuality
  $g.Clear([System.Drawing.Color]::Transparent)
  $g.DrawImage($bmp, 0, 0, 96, 96)
  $g.Dispose(); $bmp.Dispose(); $bmp = $small
}
$dir = Split-Path $Out -Parent
if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir | Out-Null }
$bmp.Save($Out, [System.Drawing.Imaging.ImageFormat]::Png)
$bmp.Dispose()
"ok"
