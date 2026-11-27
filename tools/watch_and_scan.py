"""看门狗 + 编排器（提权运行）：
  1. 每 45s 轮询全部池成员盘的真实 SMART C5/C6（WMI 原始属性 197/198，
     失败则回退 Get-StorageReliabilityCounter 的未纠正/纠正读错误）
  2. 任一 ≥16（用户规则）→ 追加 stop_events.json；
     若触发盘属于仍在运行的旧扫描（PID 22196）→ 强制结束旧扫描
  3. 旧扫描退出后 → 启动 scan_content_index2.py（断点续扫剩余盘）
  4. 新扫描完成：无停止事件 → 自动运行 extract_freed.py 提取；
     有停止事件 → 写 HALT 标记并退出等候决策
"""
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

OUT = ROOT / "tools" / "out"
STOP_EVENTS = OUT / "stop_events.json"
HALT = OUT / "HALT"
PY = sys.executable
OLD_PID = 22196
OLD_DISKS = {1, 2, 127, 192, 195}
ALL_DISKS = {1, 2, 127, 191, 192, 193, 194, 195}
THRESH = 16

POLL_PS = r"""
$pdmap = @{}
Get-CimInstance Win32_DiskDrive | ForEach-Object {
  $n = $_.DeviceID -replace '\\\\.\\PHYSICALDRIVE', ''
  if ($n -match '^\d+$') { $pdmap[$_.PNPDeviceID.ToUpper()] = [int]$n }
}
$res = @()
Get-CimInstance -Namespace root/wmi -ClassName MSStorageDriver_FailurePredictData -ErrorAction SilentlyContinue | ForEach-Object {
  $key = $_.InstanceName.ToUpper()
  $pd = $null
  foreach ($k in $pdmap.Keys) { if ($key -eq $k -or $key.StartsWith($k)) { $pd = $pdmap[$k]; break } }
  if ($null -eq $pd) { return }
  $vs = $_.VendorSpecific
  $c5 = -1; $c6 = -1
  for ($off = 2; $off + 12 -le $vs.Length; $off += 12) {
    $id = $vs[$off]
    if ($id -eq 197 -or $id -eq 198) {
      $raw = [long]0
      for ($b = 0; $b -lt 6; $b++) { $raw += [long]$vs[$off + 5 + $b] * [math]::Pow(256, $b) }
      if ($id -eq 197) { $c5 = $raw } else { $c6 = $raw }
    }
  }
  if ($c5 -ge 0 -or $c6 -ge 0) { $res += [pscustomobject]@{ pd = $pd; c5 = $c5; c6 = $c6 } }
}
Get-PhysicalDisk -ErrorAction SilentlyContinue | ForEach-Object {
  $pd = [int]$_.DeviceId
  $have = $false
  foreach ($r in $res) { if ($r.pd -eq $pd) { $have = $true } }
  if (-not $have) {
    $rc = $_ | Get-StorageReliabilityCounter -ErrorAction SilentlyContinue
    if ($rc) { $res += [pscustomobject]@{ pd = $pd; c5 = -1; c6 = -1;
      unc = [int]($rc.ReadErrorsUncorrected); cor = [int]($rc.ReadErrorsCorrected) } }
  }
}
$res | ConvertTo-Json -Compress
"""


def poll_smart():
    r = subprocess.run(["powershell", "-NoProfile", "-EncodedCommand",
                        to_enc(POLL_PS)], capture_output=True, text=True, timeout=60)
    out = r.stdout.strip()
    if not out:
        return []
    try:
        d = json.loads(out)
        if isinstance(d, dict):
            d = [d]
        for row in d:
            row["pd"] = int(row["pd"])
        return d
    except Exception as ex:
        log(f"SMB 解析失败: {ex}: {out[:200]}")
        return []


def to_enc(s):
    import base64
    return base64.b64encode(s.encode("utf-16-le")).decode()


def log(m):
    print(m, flush=True)


def append_event(rec):
    ev = []
    if STOP_EVENTS.exists():
        try:
            ev = json.loads(STOP_EVENTS.read_text(encoding="utf-8"))
        except Exception:
            ev = []
    ev.append(rec)
    STOP_EVENTS.write_text(json.dumps(ev, ensure_ascii=False, indent=1), encoding="utf-8")


def process_alive(pid):
    try:
        out = subprocess.check_output(
            ["tasklist", "/FI", f"PID eq {pid}"], text=True, timeout=30)
        return str(pid) in out
    except Exception:
        return True


def main():
    log("== 看门狗启动 ==")
    cor_base = {}
    halted = False
    launched = False
    scan_proc = None
    t0 = time.time()
    while True:
        rows = poll_smart()
        triggered = []
        for row in rows:
            pd = row["pd"]
            if pd not in ALL_DISKS:
                continue
            c5, c6 = row.get("c5", -1), row.get("c6", -1)
            unc, cor = row.get("unc", -1), row.get("cor", -1)
            hit = False
            why = []
            if c5 >= THRESH:
                hit, why = True, [f"C5={c5}"]
            if c6 >= THRESH:
                hit, why = True, why + [f"C6={c6}"]
            if unc >= 0 and unc >= THRESH:
                hit, why = True, why + [f"Uncorrected={unc}"]
            if cor >= 0:
                if pd not in cor_base:
                    cor_base[pd] = cor
                delta = cor - cor_base[pd]
                if delta >= THRESH:
                    hit, why = True, why + [f"CorrectedΔ={delta}"]
            if hit:
                triggered.append((pd, why, c5, c6, unc, cor))
        for pd, why, c5, c6, unc, cor in triggered:
            rec = dict(time=time.strftime("%Y-%m-%d %H:%M:%S"), disk_id=DISK_BY_PD[pd],
                       physicaldrive=pd, c5=c5, c6=c6, uncorrected=unc,
                       corrected=cor, reason=why)
            append_event(rec)
            halted = True
            log(f"!! 停止事件: 盘{DISK_BY_PD[pd]} (PD{pd}) {why}")
            if OLD_PID in OLD_DISKS and process_alive(OLD_PID):
                try:
                    subprocess.run(["taskkill", "/F", "/PID", str(OLD_PID)],
                                   capture_output=True, timeout=30)
                    log(f"!! 已强制结束旧扫描 (PID {OLD_PID})")
                except Exception as ex:
                    log(f"旧扫描结束失败: {ex}")
        # 旧扫描退出 → 启动新扫描
        if not launched and not process_alive(OLD_PID):
            launched = True
            cmd = [PY, "-I", str(ROOT / "tools" / "scan_content_index2.py")]
            log("== 旧扫描已退出，启动续扫 ==")
            scan_proc = subprocess.Popen(cmd, stdout=open(OUT / "scan2.log", "w",
                                          encoding="utf-8"), stderr=subprocess.STDOUT)
        if scan_proc is not None:
            ret = scan_proc.poll()
            if ret is not None:
                log(f"== 新扫描退出 (ret={ret}) ==")
                break
        if halted and HALT.exists():
            pass
        time.sleep(45)
    # 收尾
    if halted or HALT.exists():
        HALT.write_text("halted\n", encoding="utf-8")
        log("== 有停止事件 → 不运行提取，等候决策 ==")
    else:
        log("== 无停止事件 → 自动运行绑定提取 ==")
        subprocess.run([PY, "-I", str(ROOT / "tools" / "extract_freed.py")],
                       stdout=open(OUT / "extract_freed.log", "w", encoding="utf-8"),
                       stderr=subprocess.STDOUT)
        log("== 提取完成 ==")
    log(f"== 看门狗结束 ({time.time() - t0:.0f}s) ==")
    return 0


DISK_BY_PD = {2: 1, 6: 2, 7: 127, 4: 191, 9: 192, 5: 193, 3: 194, 8: 195}

if __name__ == "__main__":
    try:
        sys.exit(main())
    except BaseException:
        import traceback
        print(traceback.format_exc(), file=sys.stderr)
        sys.exit(2)
