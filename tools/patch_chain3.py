# -*- coding: utf-8 -*-
"""chain_anchor.py 补丁 3：性能优化（首元素预检 + 盘带剪枝）。"""
import sys

P = "tools/chain_anchor.py"
src = open(P, encoding="utf-8").read()

# 1. mkv 候选：首元素预检（避免 120 次 1MB join + 全量解析）
c_old = ('        if codec == "mkv":\n'
         '            from stream_bind import mkv_chain, _vint\n'
         '            # 密度预过滤：真视频数据块非零词占比 >30%，垃圾/零块直接排除\n'
         '            for c in chunks5:\n'
         '                w = np.frombuffer(c, dtype="<u8")\n'
         '                if np.count_nonzero(w) < 0.3 * w.size:\n'
         '                    return None\n'
         '            surv = []\n'
         '            for perm in permutations(range(5), 4):\n'
         '                buf = b"".join(chunks5[i] for i in perm)\n'
         '                start = pending\n'
         '                if start >= len(buf):\n'
         '                    continue\n'
         '                steps, end, cl, nb = mkv_chain(buf, start)\n'
         '                if steps < 6 or end < MIN_COVER:\n'
         '                    continue\n'
         '                surv.append(perm)')
c_new = ('        if codec == "mkv":\n'
         '            from stream_bind import mkv_chain, _vint\n'
         '            # 密度预过滤：真视频数据块非零词占比 >30%，垃圾/零块直接排除\n'
         '            for c in chunks5:\n'
         '                w = np.frombuffer(c, dtype="<u8")\n'
         '                if np.count_nonzero(w) < 0.3 * w.size:\n'
         '                    return None\n'
         '            # 首元素预检：边界处必须能解析出合法元素（每候选 5 次\n'
         '            # 12 字节检查替代 120 次 1MB 解析）\n'
         '            viable = []\n'
         '            for i0 in range(5):\n'
         '                c0 = chunks5[i0]\n'
         '                p = pending\n'
         '                if p + 2 > len(c0):\n'
         '                    continue\n'
         '                r = _vint(c0, p)\n'
         '                if not r:\n'
         '                    continue\n'
         '                idv, ilen = r\n'
         '                r2 = _vint(c0, p + ilen)\n'
         '                if not r2:\n'
         '                    continue\n'
         '                szv, slen = r2\n'
         '                if ilen + slen + szv < 8:\n'
         '                    continue\n'
         '                viable.append(i0)\n'
         '            if not viable:\n'
         '                return None\n'
         '            surv = []\n'
         '            for perm in permutations(range(5), 4):\n'
         '                if perm[0] not in viable:\n'
         '                    continue\n'
         '                buf = b"".join(chunks5[i] for i in perm)\n'
         '                start = pending\n'
         '                if start >= len(buf):\n'
         '                    continue\n'
         '                steps, end, cl, nb = mkv_chain(buf, start)\n'
         '                if steps < 6 or end < MIN_COVER:\n'
         '                    continue\n'
         '                surv.append(perm)')
assert c_old in src, "c"
src = src.replace(c_old, c_new)

# 2. 盘带剪枝：候选组与 A 组盘交集 ≥3 才参与检验（66% 相邻组 ≥4）
h_old = ('                    states = walk_boundary(e, info, A_E, cur)\n'
         '                    if not states:\n'
         '                        dbg["no-states"] += 1\n'
         '                        continue\n'
         '                    # 候选：无锚组 + 已解组（代际检验）\n'
         '                    hit = None\n'
         '                    bound_gis = {g for g, _ in chain_bindings.values()}\n'
         '                    for gi, slabs in unanch.items():\n'
         '                        if gi in bound_gis:\n'
         '                            continue          # 已被其它 E 绑定')
h_new = ('                    states = walk_boundary(e, info, A_E, cur)\n'
         '                    if not states:\n'
         '                        dbg["no-states"] += 1\n'
         '                        continue\n'
         '                    # 候选：无锚组 + 已解组（代际检验）\n'
         '                    # 盘带剪枝：选用规律 66% 相邻组共享 ≥4 盘，\n'
         '                    # 交集 <3 的候选先跳过（后续轮次补测）\n'
         '                    A_disks = {s[0] for s in cur[A_E].values()}\n'
         '                    hit = None\n'
         '                    bound_gis = {g for g, _ in chain_bindings.values()}\n'
         '                    deferred = []\n'
         '                    for gi, slabs in unanch.items():\n'
         '                        if gi in bound_gis:\n'
         '                            continue          # 已被其它 E 绑定\n'
         '                        if len({s[0] for s in slabs} & A_disks) < 3:\n'
         '                            deferred.append(gi)\n'
         '                            continue')
assert h_old in src, "h"
src = src.replace(h_old, h_new)

# 3. 候选循环尾部：deferred 组第二轮补测
t_old = ('                        if hit:\n'
         '                            break\n'
         '                    if not hit and B_E in bindings:')
t_new = ('                        if hit:\n'
         '                            break\n'
         '                    if not hit:\n'
         '                        for gi in deferred:\n'
         '                            slabs = unanch[gi]\n'
         '                            chunks5 = row0.get(gi)\n'
         '                            if chunks5 is None:\n'
         '                                chunks5 = [chunk_of(s, 0) for s in slabs]\n'
         '                                row0[gi] = chunks5\n'
         '                            for st in states:\n'
         '                                perm = check_candidate(st, chunks5,\n'
         '                                                       slabs, slabs)\n'
         '                                if perm:\n'
         '                                    hit = (gi, slabs, perm, st)\n'
         '                                    break\n'
         '                            if hit:\n'
         '                                break\n'
         '                    if not hit and B_E in bindings:')
assert t_old in src, "t"
src = src.replace(t_old, t_new)

open(P, "w", encoding="utf-8", newline="\n").write(src)
print("patched v3")
