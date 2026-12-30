# Background Explorer-opening broker for the music converter GUI.
# It is started as a sibling process by the top-level .bat launcher, because
# Windows PowerShell launched from Python can hang inside Shell.Application.
# Keep this file ASCII-only: Windows PowerShell 5.1 needs a BOM for UTF-8 scripts.
$ErrorActionPreference = 'Stop'
$appDir = $PSScriptRoot
$topDir = Split-Path -Parent $appDir
$dataDir = Join-Path (Join-Path $topDir 'generated-data') 'data'
$queueDir = Join-Path $dataDir 'open-requests'
$readyFile = Join-Path $dataDir 'open-broker.ready'
$stopFile = Join-Path $dataDir 'open-broker.stop'
$errorFile = Join-Path $dataDir 'open-broker-errors.log'

if (-not (Test-Path -LiteralPath $dataDir -PathType Container)) {
    New-Item -ItemType Directory -Path $dataDir -Force | Out-Null
}
if (-not (Test-Path -LiteralPath $queueDir -PathType Container)) {
    New-Item -ItemType Directory -Path $queueDir -Force | Out-Null
}

# Only one broker should service the GUI. Local namespace is per desktop session.
$mutex = New-Object System.Threading.Mutex($false, 'Local\MusicConverterOpenBroker.v1')
$owned = $false
try {
    $owned = $mutex.WaitOne(0)
} catch [System.Threading.AbandonedMutexException] {
    $owned = $true
}
if (-not $owned) {
    exit 0
}

# Explorer is opened by this background process, not by the foreground Tk window.
# After Explore() returns, locate the relevant Explorer window and raise it
# explicitly. Without this, repeated requests can leave a new window behind
# windows that were already open (Windows may refuse the implicit activation).
Add-Type @"
using System;
using System.Runtime.InteropServices;
using System.Text;
public static class MusicConverterOpenNative {
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] public static extern bool IsWindow(IntPtr hwnd);
    [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr hwnd);
    [DllImport("user32.dll")] public static extern bool ShowWindowAsync(IntPtr hwnd, int cmd);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hwnd);
    [DllImport("user32.dll")] public static extern bool BringWindowToTop(IntPtr hwnd);
    [DllImport("user32.dll")] public static extern void SwitchToThisWindow(IntPtr hwnd, bool alt);
    [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr hwnd, IntPtr after, int x, int y, int cx, int cy, uint flags);
    [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hwnd, out uint pid);
    [DllImport("user32.dll")] public static extern bool AttachThreadInput(uint idAttach, uint idAttachTo, bool attach);
    [DllImport("kernel32.dll")] public static extern uint GetCurrentThreadId();

    public static bool BringToFront(IntPtr hwnd) {
        if (hwnd == IntPtr.Zero || !IsWindow(hwnd)) return false;
        IntPtr currentForeground = GetForegroundWindow();
        uint pid;
        uint foregroundThread = GetWindowThreadProcessId(currentForeground, out pid);
        uint thisThread = GetCurrentThreadId();
        bool attached = false;
        try {
            if (foregroundThread != 0 && foregroundThread != thisThread) {
                attached = AttachThreadInput(thisThread, foregroundThread, true);
            }
            // Restore a minimized window. Temporarily put it in the topmost
            // band, then immediately back to the normal band: this brings it
            // above every normal window without leaving it always-on-top.
            ShowWindowAsync(hwnd, IsIconic(hwnd) ? 9 : 5);
            SetWindowPos(hwnd, new IntPtr(-1), 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0040);
            SetWindowPos(hwnd, new IntPtr(-2), 0, 0, 0, 0, 0x0001 | 0x0002);
            BringWindowToTop(hwnd);
            SetForegroundWindow(hwnd);
            SwitchToThisWindow(hwnd, true);
            System.Threading.Thread.Sleep(220);
            return GetForegroundWindow() == hwnd;
        } finally {
            if (attached) AttachThreadInput(thisThread, foregroundThread, false);
        }
    }
}
"@

function Write-BrokerError([string]$message) {
    try {
        $line = (Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + ' ' + $message
        Add-Content -LiteralPath $errorFile -Value $line -Encoding UTF8
    } catch {}
}

function Get-FolderKey([string]$path) {
    if ([string]::IsNullOrWhiteSpace($path)) { return '' }
    try {
        return [System.IO.Path]::GetFullPath($path).TrimEnd('\').ToLowerInvariant()
    } catch {
        return ''
    }
}

function Get-ExplorerWindowAt([string]$folderKey) {
    # Prefer the most recently created matching window (Shell.Windows is
    # enumerated in z/creation order; take the last match).
    $match = [IntPtr]::Zero
    foreach ($w in @($shell.Windows())) {
        try {
            $url = [string]$w.LocationURL
            if ($url.StartsWith('file:', [System.StringComparison]::OrdinalIgnoreCase)) {
                $local = ([System.Uri]$url).LocalPath
                if ((Get-FolderKey $local) -eq $folderKey) {
                    $match = [IntPtr]$w.HWND
                }
            }
        } catch {}
    }
    return $match
}

function Raise-ExplorerWindow([IntPtr]$hwnd, [string]$why) {
    for ($attempt = 0; $attempt -lt 3; $attempt++) {
        if ([MusicConverterOpenNative]::BringToFront($hwnd)) { return $true }
        Start-Sleep -Milliseconds 160
    }
    Write-BrokerError ($why + ': could not bring Explorer window ' + $hwnd.ToInt64() + ' to the foreground')
    return $false
}

try {
    Remove-Item -LiteralPath $stopFile -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $errorFile -Force -ErrorAction SilentlyContinue
    Set-Content -LiteralPath $readyFile -Value $PID -Encoding Ascii
    $shell = New-Object -ComObject Shell.Application
    while (-not (Test-Path -LiteralPath $stopFile)) {
        $requests = @(Get-ChildItem -LiteralPath $queueDir -Filter '*.json' -File -ErrorAction SilentlyContinue | Sort-Object Name)
        foreach ($request in $requests) {
            try {
                $raw = [System.IO.File]::ReadAllText($request.FullName, [System.Text.Encoding]::UTF8)
                $item = $raw | ConvertFrom-Json
                $target = [string]$item.path
                if ([System.IO.Directory]::Exists($target)) {
                    $folder = $target
                } elseif ([System.IO.File]::Exists($target)) {
                    $folder = [System.IO.Path]::GetDirectoryName($target)
                } else {
                    throw ('Target no longer exists: ' + $target)
                }
                $folder = [System.IO.Path]::GetFullPath($folder)
                $folderKey = Get-FolderKey $folder

                # Reuse an existing window for the same folder. This avoids
                # piling up duplicate windows when the user clicks repeatedly.
                $existing = Get-ExplorerWindowAt $folderKey
                if ($existing -ne [IntPtr]::Zero) {
                    $null = Raise-ExplorerWindow $existing 'existing window'
                    continue
                }

                $before = @{}
                foreach ($w in @($shell.Windows())) {
                    try { $before[[string]$w.HWND] = $true } catch {}
                }
                $null = $shell.Explore($folder)

                # Explore is asynchronous. Wait for the new HWND, then raise
                # that exact window so it cannot be left beneath older windows.
                $opened = [IntPtr]::Zero
                $deadline = [DateTime]::UtcNow.AddMilliseconds(3500)
                while ([DateTime]::UtcNow -lt $deadline) {
                    Start-Sleep -Milliseconds 90
                    foreach ($w in @($shell.Windows())) {
                        try {
                            $hwnd = [IntPtr]$w.HWND
                            if ($before.ContainsKey([string]$hwnd)) { continue }
                            $url = [string]$w.LocationURL
                            if (-not $url.StartsWith('file:', [System.StringComparison]::OrdinalIgnoreCase)) { continue }
                            if ((Get-FolderKey ([System.Uri]$url).LocalPath) -eq $folderKey) {
                                $opened = $hwnd
                                break
                            }
                        } catch {}
                    }
                    if ($opened -ne [IntPtr]::Zero) { break }
                }
                if ($opened -eq [IntPtr]::Zero) {
                    # The shell may reuse an existing window instead of making
                    # a new HWND. In that case raise the matching window too.
                    $opened = Get-ExplorerWindowAt $folderKey
                }
                if ($opened -ne [IntPtr]::Zero) {
                    $null = Raise-ExplorerWindow $opened 'new window'
                } else {
                    Write-BrokerError ('Explorer window not found after 3500 ms: ' + $folder)
                }
            } catch {
                Write-BrokerError $_.Exception.Message
            } finally {
                Remove-Item -LiteralPath $request.FullName -Force -ErrorAction SilentlyContinue
            }
        }
        Start-Sleep -Milliseconds 120
    }
} finally {
    Remove-Item -LiteralPath $readyFile -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $stopFile -Force -ErrorAction SilentlyContinue
    if ($owned) {
        try { $mutex.ReleaseMutex() } catch {}
        try { $mutex.Dispose() } catch {}
    }
}
