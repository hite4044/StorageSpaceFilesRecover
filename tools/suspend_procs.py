import ctypes, sys, os
# NtSuspendProcess 挂起指定 PID（需提权）
ntdll = ctypes.WinDLL("ntdll")
NtSuspendProcess = ntdll.NtSuspendProcess
NtSuspendProcess.argtypes = [ctypes.c_void_p]
PROCESS_SUSPEND_RESUME = 0x0800
import subprocess
out = subprocess.run(["powershell", "-NoProfile", "-Command",
    "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | Select-Object -ExpandProperty ProcessId"],
    capture_output=True, text=True).stdout.split()
me = os.getpid()
pids = [int(x) for x in out if x.strip().isdigit() and int(x) != me]
k32 = ctypes.WinDLL("kernel32")
for pid in pids:
    h = k32.OpenProcess(PROCESS_SUSPEND_RESUME, False, pid)
    if h:
        st = NtSuspendProcess(h)
        print(f"pid {pid}: suspend {'OK' if st == 0 else 'FAIL ' + str(st)}")
        k32.CloseHandle(h)
    else:
        print(f"pid {pid}: OpenProcess FAIL")
