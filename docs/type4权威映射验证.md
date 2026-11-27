# type4 权威映射：三个关键问题的回答（2026-11-19）

## 问题1：191/193/194 旧盘的 magic 头中有 DNG 类型吗？

**有，但位定义不受混版影响。** 旧盘 `scan_content_index.py` 的位定义：
```
bit0=jpg bit1=mkv bit2=tiff_le bit3=tiff_be bit4=par2 bit5=zip(32) bit6=mp4(64)
```
新版 `scan_content_index2.py`：
```
bit0=jpg bit1=mkv bit2=dng/tiff(II*\*或MM) bit3=zip(8) bit4=par2 bit5=mp4(32)
```

实测旧盘 flag 分布：
| 盘 | flag4(tiff_le=DNG) | flag8(tiff_be) | flag64(旧mp4) | flag32(旧zip/新mp4) |
|---|---|---|---|---|
| 191 | 13 | 0 | 23 | 0 |
| 193 | 8 | 0 | 18 | 2 |
| 194 | 11 | 0 | 34 | 0 |

**关键**：DNG/ tiff_le = flag4 在**新旧版位定义相同**（都是 bit2），所以 DNG 头**没有混版问题**。
混版只影响 mp4（32↔64）与 zip（8↔32）——这解释了为什么之前 57 个"mp4 无头"是混版假象、
而 DNG 头能命中。DNG 的瓶颈不是头没找到，而是头 slab 进不了 XOR-0 簇（指纹被覆盖）。

## 问题2：现有聚类算法的采样位置差异

| 结果/工具 | 算法 | 采样行 | 备注 |
|---|---|---|---|
| `fp_v2.npz` | blake2b→改用 XOR (`bitwise_xor.reduce`) | **2 行 [0,512]** | `fp_index_v2.py` ROWS=(0,512) |
| `xor0_groups.json` (3,085簇) | pair 反查 XOR-0 | **2 行 [0,512]** | `cluster_v2.py`，D==143 磁盘序约束 |
| `new_rows_fps.npz` | XOR 指纹 | **5 行 [100,300,600,800,1000]** | GPU 攻坚用 |
| `cluster_refine.py` | 7 行打分 | **7 行合并** | 发现 588 个 v1 假簇 |
| `orphan_recluster.py` | pair+searchsorted 重聚类 | 7 行 | 0 新簇（证据已毁） |

**核心差异**：权威聚类只用 2 行，碰撞率高 → 3,085 簇中 **588 个是假簇**（v1 哈希时代遗留，
v2 两行 XOR≠0）。7 行验证把假簇揪出，但重新聚类也配不出新簇——因为假簇成员的指纹已被覆盖。

注意 `content_index/disk_*.npz` 的 `fps` 是 **blake2b 哈希**（非线性，无 XOR-0 性质），
不能用于 XOR 匹配——这是早期混淆的根源。XOR 指纹必须按整块 uint64 XOR 现算。

## 问题3：能否用 type4 映射纠正聚类结果？

**能，而且这是最强的证据源——实测纠正了错误绑定。**

`tools/out/slots_dump.json` 的 `t4` 字段是 Storage Spaces **type4 slab 映射**（从物理盘元数据解析）：
```
[slot, D, E, seq, disk, phys]   # D=143(数据盘), E=虚拟组, seq=列号(0-4)
```
- 11,660 条记录，覆盖 **2,330 个 E**（E0~E11328 连续 + E11520/E11916）
- 每个 E 恰好 5 列 —— **这就是 E→(col→slab) 的权威映射**，直接给出答案，
  不用再靠 magic 锚定 + 内容判据推断。

### 实测：type4 与现有绑定对比
| E | type4 | 现有绑定 | 结论 |
|---|---|---|---|
| 11124 | 完整 | 无绑定 | 新增 |
| 11128 | 与 rebuild 一致 | rebuild au=1.0 | ✓ 确认（492）|
| 11132 | 与 rebuild 一致 | rebuild au=1.0 | ✓ 确认 |
| 11328 | 权威值 | rebuild_b 的绑定**不同** | ✗ 纠正（type4 au=1.0）|
| 11520 | 与 solved/recheck 一致 | au=1.0 | ✓ 确认 |
| 11916 | 权威值 | stream 绑定**不同** | ✗ 纠正（type4 au=1.0）|

au 验证：5/6 个 type4 绑定 score=1.0（E11124 无视频文件，None）→ **type4 权威且正确**。

### 已实施
- 生成 `tools/out/group_maps_type4.json`（6 个需求E，trust=99 最高优先级）
- `extract_session.py` / `final_status.py` 已并入（信任度 99，覆盖旧错绑）

### 局限
type4 只覆盖 6/156 个需求 E——deleted 文件的 E 大多在 11332~11896 范围，
而 type4 表在 E11328 后断档（只有 E11520/E11916 两个孤立记录）。
原因：这些 E 的 type4 记录所在元数据槽在删除后被复用/覆盖，或属另一代映射。
重扫其它盘的 store 无益——5 个 store 副本槽数相同（都是 11708 非空），是同一份元数据。

## 结论
- type4 是判定 E↔簇的**金标准**，但覆盖不全（只对 6 个需求 E 有效）。
- 它纠正了 2 个此前靠内容推断得出的**错误绑定**（E11328/E11916），并确认了 492 等正确绑定。
- 剩余 24 个未绑 E 无 type4 记录，只能靠已有的 magic/流证据——但这些已到物理极限。

## 交付物
- `tools/out/group_maps_type4.json`（6 个权威绑定）
- `tools/verify_type4.py`（au 验证，5/6 score=1.0）
- `tools/out/verify_type4.log`
- `tools/out/slots_dump.json`（type4 原始数据）
