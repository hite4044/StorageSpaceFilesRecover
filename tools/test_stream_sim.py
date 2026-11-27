# -*- coding: utf-8 -*-
"""stream_bind 端到端模拟测试：把真实输出文件按 (c0+k)%5 列轮转切成
5 个假 slab，追踪器从零绑定开始试探，验证能否完整重建列映射。
零读盘（数据来自已审计通过的输出文件）。"""
import json
import os
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__))))
from stream_bind import track_mkv, track_mp4

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sess = json.load(open(os.path.join(ROOT, "tools", "out", "extract_session.json"),
                      encoding="utf-8"))
rep = json.load(open(os.path.join(ROOT, "tools", "out", "audit_report.json"),
                     encoding="utf-8"))
ok = set(rep["ok"])
CHUNK = 1 << 18


def load(ext, min_mb):
    for v in sess["done"].values():
        fn = os.path.basename(v.get("file", ""))
        if fn in ok and fn.endswith(ext):
            p = v["file"]
            sz = os.path.getsize(p)
            if sz >= min_mb * 1e6:
                ncl = sz // (1 << 20)
                return dict(name=fn, size=sz,
                            lcn_runs=[[i, 1] for i in range(ncl)], file=p)
    return None


def simulate(e, track_fn, label, decoy_file=None):
    """真实干扰模拟：主文件块按列轮转入桶（c0 列 = 桶 c0），其余 4 桶
    填充干扰文件（另一文件）的顺序块——错候选是异文件数据，接近真实
    场景（聚类组的 5 个 slab = 5 个不同文件的数据）。"""
    NBLK = 128                       # 32MB / 256KB
    c0 = 3
    blocks = []
    for k in range(NBLK):
        blocks.append((k * CHUNK, 4, k // 4, (c0 + k) % 5))
    store = {}                       # 桶号 -> {rin: bytes}
    with open(e["file"], "rb") as f:
        for (foff, E, rin, col) in blocks:
            f.seek(foff)
            store.setdefault(col, {})[rin] = f.read(CHUNK)
    dsrc = decoy_file or e["file"]
    with open(dsrc, "rb") as f:
        for col in range(5):
            if col == c0:
                continue
            for rin in range(NBLK // 4):
                f.seek((rin * 5 + col) * CHUNK)
                store.setdefault(col, {})[rin] = f.read(CHUNK)
    chunk_of = lambda s, rin: store.get(s[0] - 900, {}).get(rin, b"\x00" * CHUNK)
    groups_all = {4: [(0, [(900 + i, 0) for i in range(5)])]}
    binding = {4: {blocks[0][3]: (900 + blocks[0][3], 0)}}
    new = {}
    res = track_fn(e, blocks, binding, new, chunk_of, groups_all)
    ok_b = sum(1 for E, cm in res.items() for c, s in cm.items()
               if s[0] - 900 == c)
    tot = sum(len(cm) for cm in res.values())
    print(f"  {label}: 绑定 {tot} 列，正确 {ok_b}")
    for E, cm in sorted(res.items()):
        print("    E%d: " % E + " ".join(f"c{c}->s{s[0]-900}" for c, s in sorted(cm.items())))
    return res


def main():
    for ext, fn_name in ((".mkv", track_mkv), (".mp4", track_mp4)):
        e = load(ext, 100)
        if not e:
            print(f"无 {ext} 测试文件")
            continue
        d = None
        for v in sess["done"].values():
            fn = os.path.basename(v.get("file", ""))
            if fn in ok and fn.endswith(ext) and v["file"] != e["file"]:
                d = v["file"]
                break
        dname = os.path.basename(d)[:24] if d else "自身"
        print(f"\n== {ext} 追踪模拟: {e['name'][:30]} | 干扰: {dname} ==")
        simulate(e, fn_name, ext.upper(), decoy_file=d)


if __name__ == "__main__":
    main()
