# 任务：MKV 块级 timecode 判据 + rejected 闭环

（从"任务-sei-au-delay判别.md"拆出的独立任务。au 判据的实现与验证见该文档；
本任务覆盖 mkv 容器层判据与组选择的 rejected 闭环。）

## 背景 / 发现

用户第二个观察：SimpleBlock 头含 track VINT + **rel_tc(int16 有符号)** + flags，
音频/视频块各自按帧率均匀递增——错列时应跳变，可判错。
根目录提供 mkvinfo.exe（mkvtoolnix）解析工具。

## 机理

### mkvinfo 对照（501 mkv）
- 视频 track 1（30fps）：块 tc 0/100/33/67/200ms——**显示序**（B 帧乱序），
  流序差分天然不均匀 → 不作判据；
- 音频 track 2/3：**21ms 等差递增**（48kHz/1024），无重排 → 流序严格单调。

### 关键机制辨析（为什么之前 EBML 层会漏）
1. EBML 对 SimpleBlock payload **不透明**（size 跳过）——错列发生在帧数据内部时
   容器层无感；只有错块恰含 Cluster 头/块头才暴露（Cluster 边界 2-12MB 一个，
   占 4096 块中 ~100-500 个）；
2. 块级 tc 的**集合**不变（值随块走）→ 判据必须用**流序差分**，不能排序；
3. 音频块小（500B）几乎不跨 256KB 边界 → 错列必破坏其流序；视频帧大可跨块
   → 视频判据弱。

与 au 判据互补：tc 抓"块整体搬运"（EBML 层），au 抓"数据撕裂"（解码层，
EBML 跳过的部分——如 326 的 4 处 ±1 乱序 EBML 无感、au 检出）。

## 实现（stream_bind.py）

- `mkv_block_tc_scan`：EBML 遍历 Cluster(0x1F43B675)/Timecode(0x67)/
  SimpleBlock(0x23)/Block(0x21)，按 track 收集流序 abs_tc = cluster_tc + rel_tc；
- `block_tc_score`：各 track 流序差分 [0,100ms] 占比取最优（音轨正常≈1.0）。

## 三层判据（recheck_score1.strong_verify mkv 分支）

① EBML 层 block_tc：样本≥200 且 score==1.0 → 强通过；score<1.0（tc 跳变）
   或 0<样本<200（EBML 断裂）→ **判死**；
② 解码层 au 盲扫：零坏差 → 强通过，否则判死；
③ POC 兜底（①②都 frozen/不足）。
mp4 分支 au 同样收紧为**零坏差**：正常流实测 450-1000 样本零坏差；
任何缺口（如 au 3→50）= 错列。

## rejected 闭环（信任度盲区修复）

- 实证：E11528 的 score≥2 错组压制 au 零坏差的正确组 gi33 → 497 EBML 全断。
- recheck 候选扩展到同 E **全部源**（107 组/90 E，含 score≥2/chain 占位者）；
  每候选先测原 colmap（快路径），判死者记 `rejected` 并搜排列翻案；
- 输出 `group_maps_recheck.json` 增 `rejected` 清单；
  extract_session 将 rejected 组 trust=0 → e2group 自动落到零坏差组。

## 成果

| 文件 | 修复前 | 修复后 |
|---|---|---|
| **497**（E11528 头组） | B✗，block_tc 样本=0（EBML 全断） | **668 样本 1.000，A✓B✓**（时长 9:06） |
| 068（E11512） | A✗B✗ | 1082 au 1.000，**A✓B✓** |
| 069（E11516） | A✗B✗ | 1041 au 1.000，**A✓B✓** |
| 0001（E11844） | A✗B✗ | 261 au 1.000（数据区修好；moov 尾缺失待尾组绑定） |
| 492（E11128） | 12 候选全判死（全量 au 0.948，缺口 au 3→50 ≈46 帧） | 缺口定位待做 |

recheck 全量：52 通过 / 5 修正 / **判死 28** / 38 未决（16.2s）。

## 后续
- 492 缺口定位：au 3→50 的缺失帧区间反查错块所在 rin/列；
- chain_anchor 跨组边界接入 au 线性比较 + block_tc；
- 未绑定 E 的候选簇用 au/tc 判据**从零重建**列映射（见"任务-未绑定组建列映射"）。
