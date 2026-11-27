---
name: project-storage-spaces-recovery
description: 用户正在开发从 Windows 存储空间（重点 parity 空间）恢复已删除文件数据的 Python 软件
metadata:
  node_type: memory
  type: project
  originSessionId: sess_e026e87e-25c3-46ed-9948-0aa5fd854bfe
---

用户目标：开发从 Windows Storage Spaces（存储空间，重点奇偶校验 parity 空间）恢复已删除文件数据的软件。观察到的现象：文件删除后经 Windows 抽象层（虚拟磁盘）读原位置全为 0，但物理硬盘直读证明数据块仍在 → 需绕过抽象层直读物理盘。工作目录 `D:\儿子文件\编程\python\PyCharm项目\StorageSpaceFilesRecover`。截至 2026-11-14 处于信息调研阶段，存储空间尚未接入本机。

2026-11-14 调研结论（详见当日会话报告）：
- 开源参考实现：KimVegetable/StorageSpaceReconstructor（SSR，Python，支持 simple/2mirror/3mirror/parity/2parity，Win8~Server2019），配套论文 Junho Kim《Digital forensic investigation methodology for Storage Space Based on the NIST digital forensic process》（J Forensic Sci 2022，DOI 10.1111/1556-4029.14992）。
- SpacePort 元数据签名与布局（SSR 实证）：SPACEDB 头（0x00 起签名 b'PHYSICALD'，0x08 起 8 字节内部版本号，0x10 起 _DLDM_VER_MS(4B) 与 _DLDM_VER_MS+2(4B)，大端；Win8/2012 与 Win10+ 头部字段布局不同）、SDBC（签名 b'SDBC    '，+0x10 池 GUID、+0x24 SDBB 条目大小、+0x28 条目数，均大端）、SDBB 条目 type1(池)/type2(物理盘)/type3(虚拟盘)/type4(slab 映射：虚拟盘块号/parity 序号/物理盘 ID/物理盘块号)。元数据区 = SPACEDB 256MB + SDBC 256MB + SDBB 256MB/副本；数据 slab 从 SPACEDB 起第 3 块开始，物理块号 n → 分区起点 + (n+2)*0x10000000。Win8/2012 slab=1GB(0x40000000)，Win10+ slab=256MB(0x10000000)，interleave 条带单元=256KB(0x40000)。
- parity 布局（SSR 重建算法）：条带单元 256KB，校验列按行旋转；dual parity 为 6 列（4 数据+2 校验），校验对每 3 行轮转。MS 官方：单 parity≈RAID5，dual parity=Reed-Solomon（RS2+2/RS4+2/RS6+2），超大规模(12+故障域)才用 LRC。
- 删除后读 0 机理：thin provisioning 的 slab 级 deallocation，trim 后虚拟层按"read return zero"返回 0（MS Thin Provisioning 文档），整 slab 才可解分配；物理盘旧数据在复用前仍在（HDD 几乎无时限，SSD 有 TRIM/GC 风险）。
- 商业对标：R-Studio、ReclaiMe Storage Spaces Recovery（支持 parity/双 parity）、UFS Explorer、DiskGenius、DiskDrill。

2026-11-15 项目状态：
- M1-M6 完成：ssrecover/ 后端（rawdisk/spaceport/layout/virtualdisk/ntfs/engine）+ cli.py + main.py PySide6 四页向导。全管线绕过读与 Windows 直读逐字节一致；41 个已删除文件导出，用户确认全部可正常打开（照片/视频）。DiskGenius 报告比对 437/437 路径+大小精确一致。
- 关键事实：多数已删除文件的头簇已被 F: 新写入覆盖（池分配器优先复用低 phys slab）；尾/中数据在高位 phys 空闲 slab 存活。tools/harvest_previews.py 从空闲 slab 收割嵌入式预览 JPEG 18,446 张 / 4.6GB / 100% 有效。
- 已解分配 SDBB 记录 12,257 条（23,973 中）；空闲 slab 候选 14,888（tools/out/xor0_cache.npz，行 0 块头 8 字节指纹）。

2026-11-15 XOR-0 聚类 CUDA 路线（tools/xor0_cuda_cluster.py，torch 2.14.1+cu126，RTX 2060 12GB）：
- 原理：组内 5 列行 0 块头指纹异或为 0；头 8 字节是 GF(2) 线性泛函，真组⟹指纹异或 0；64 位随机指纹下偶然 5 元组期望 ≈0.3 → 命中基本全是真组，每组恰 15 种分解命中（方向掩码 q>v 减半后 15 次）。
- 踩坑结论（重要）：
  1) 显存超限触发 WDDM 系统内存回退 → 探测走 PCIe 慢 20 倍（表 L=30 8.6GB 时 2.7 single/s；L=28 2.15GB 时 6.5/s）。常驻显存必须 ≤ 可用量（12GB 减桌面占用）。
  2) pair 值是 XOR 结构的：GF(2) 线性为主的混合哈希（splitmix64）保持仿射结构 → 灾难性聚簇（游程≥32 达 18.9 万处）；纯乘法（斐波那契）哈希反而好（最大游程 35）。
  3) 真实数据 pair 值有长尾重复（最大 ×98，如 0x5555…，视频/照片填充模式）→ 重复值链超过 MAX_PROBE。修复：表按唯一值建（92.9M/93.6M），值→pair 区间（starts/cnts），命中后区间笛卡尔积还原（最大 98×98）。
  4) 无原子 GPU 线性探测表：按哈希排序 + slot = arange + cummax(h−arange)（sealed 构造），散射赋值无冲突；注意 tv[slot]=U[o] 必须同步重排。
  5) 线性探测"遇空槽即停"对任意插入顺序成立；探测越过空槽不产生假命中（sealed 不变量），故多步批评估安全。
- 自检：合成数据植入 25 组 + 3 组重复值注入 → 25/25 全找齐，3 个额外候选组=重复值固有歧义（8 字节指纹层面无解，由后续数据验证兜底）。
- 结果：外推 ~3,060 组 ≈ 12,257 解分配记录 ÷4 —— 释放 slab 几乎全部构成完整条带组。输出 tools/out/xor0_groups.json（disks + slabs[{disk,phys}]）。
- 下一步：phase_extract（用定位组推导列序，按文件 clusters 提取数据，覆盖率高优先）；然后接入 CLI/GUI。

2026-11-15 元数据时间线 + 锚点突破（M4b-2a 完成）：
- 槽位 dump（tools/dump_slots.py → slots_dump.json）：23,973 槽，type4 记录 11,660（D 分布 {143:11650, 6:8, 148:2}），**每 E 组恰 5 条记录**；E 空间 0..11916（vdisk 2.98TB 瘦供给，R: 分区在 0x2b77ff00000 = E≈11124 起）；空槽 12,265 ≈ 2,453 freed 组；E 会复用（trim 后重分配），freed 组的槽 payload 清零但 rec_no 保留。
- R: 范围（E 11124..11916）：仅 7 个已分配组（41 个已确认文件的宿主）+ ~192 个未分配 E（145 有空槽佐证 = freed，47 从未写入）；R: 组 rec_no 分散全数组（NTFS 写入时序决定）。
- **harvest off 字段 bug**：跨 slab 结转（pending）时 off 含结转长度（pending+block 的坐标）→ 12 个 mkv 锚点恒定 +0xD7F000 偏移；true_off = off - P 后行号/sub 与模型精确吻合（11/12，1 个因 slab 端重复缩略图去重位置不同）。
- **双世代模型**（mkv 实证）：实况.mkv 写入两次（同内容同簇）——gen-1 slab 被 trim 成 freed（槽 rec 8..12，数组最前），gen-2 重分配（rec 13..17 紧邻，当前映射，导出正确）。锚点 freed 组 **E=11128 已锁定**（引擎 adapter 用 part.offset_vd + vol_off，与脚本一致 → E 无歧义；时间线相邻佐证）。gen-1 缺第 1 列（其 slab 被重写致指纹破坏 → 聚类漏组的原因），可用 parity 重建（col4 在场）。
- 锚点 slab (193,1744)/(195,1436)/(1,1763)/(192,1785)：不在聚类组、不在当前分配，但在缓存 freed 集合（参与聚类但组不完整）。
- 收割片段 362 片 ≥1MB（最大 19.7MB）——整照片级片段存在，可与 437 清单尺寸精确匹配 → 直接锁定文件 → runs → E。
- **提取架构（无需全局 E↔组映射）**：删除文件的 runs → (E, rin, j) 网格确定 → 逐文件绑定：头簇魔数/整照片收割匹配/内嵌缩略图 hash → 在 freed 组中找内容吻合的组 → 绑定后该 (E) 的全部簇从绑定组提取，缺列 parity 重建。聚类组的 5 slab 结构 + 列序（dcols 全局旋转公式）直接复用。

2026-11-15 mkv gen-1 金标准测试（失败但揭示关键事实）：
- gen-1 提取三次迭代（25%覆盖 bug → 100%覆盖但全簇差异 → 列复核 12/12 一致后仍差异）。
- 结论：**freed slab 里的 mkv 内容是非线性排布**（gen-1 当时碎片化写入，runs 未知）——线性映射（含 L=54 簇偏移假设）不成立。锚点相对模型位置的偏差逐锚点不同（非恒定 Δ）。
- **但 gen-1 = gen-2 的重复内容**（12/26 内嵌 JPEG hash 完全一致）→ mkv 已由 gen-2（已分配组）恢复，gen-1 无恢复价值。追踪 gen-1 是死胡同。
- **真正目标**：从未有已分配世代的 ~396 个文件（gen-1 = 唯一世代的 freed 组）。
- **绑定方案 = 内容索引扫描**（tools/scan_content_index.py）：一次全量扫过 14,630 个 freed slab（3.7TB，8 盘并行 ~2h），记录每 256KB 块的 8B 指纹 + 魔数标志（jpg/mkv/dng/tiff/par2/zip/mp4-ftyp）→ 内容索引 → 绑定 = 查表（头魔数@rin_h → 候选 slab → 组 → parity 检测定列序 → 提取）。提取器 tools/extract_freed.py 已就绪。
- 教训：harvest 的 off 在跨 slab 结转时含 pending 长度（真实坐标需扣除）；hex 手算极易错——一律脚本算。
