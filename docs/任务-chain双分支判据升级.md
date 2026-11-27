# 任务：chain 双分支判据升级（mp4 au 主判据 + mkv 联合 TimeCode）

## 背景 / 用户要求

chain 链式锚定当前用三层判据判断"候选簇对下一个 E 是否正确"：
- mp4 分支：`nal_chain` 步数/覆盖 + **POC 锯齿**（主）
- mkv 分支：`mkv_chain` + Cluster TC 跨界线性续接 + au 最长段弱 sanity

用户要求升级：
1. **mp4 分支**：`au_cpb_removal_delay` 零坏差升为**主判据**；au 不可用（frozen/
   样本不足）或判死时**回退到 POC**。
2. **mkv 分支**：用 **SimpleBlock 的 TimeCode 与 Cluster 的 TimeCode 联合判断**，
   强调 TimeCode 的**完美连续性**（全正差分、无回退/跳变）与**增长速率恒定性**
   （按帧率决定：音频 21/22ms@48kHz-1024、视频 33/34ms@30fps）。

## 机理

### TimeCode 双层结构（MKV）
```
Cluster (0x0F43B675)
  ├─ Timecode (0xE7, 绝对毫秒)        ← Cluster 层：簇起始时刻
  └─ SimpleBlock (0xA3)
       ├─ track VINT
       ├─ rel_tc (int16 BE, 相对本 Cluster)  ← 块层
       └─ flags
abs_tc = cluster_tc + rel_tc
```
- **Cluster 层**：跨文件必须单调递增（绝对毫秒，DJI ≤30min 不回绕），错列 → 非单调/大跳。
- **SimpleBlock 层**：音频 track 流序 `abs_tc` 严格等差（21/22ms 交替，48kHz/1024），
  帧率恒定 → 差分众数稳定；错列把 256KB 块整体搬走 → 块内数百个音频块 tc 跳变。
  视频 track 按显示序存储（B 帧重排）→ 流序差分天然不均，**不作判据**。

### 联合判据
```
cluster_score = 1.0 iff 所有 Cluster TC 差分 > 0（完美连续）
track_score   = 差分众数 m 的 ±1 邻域占比（音频 track 取最优者）
joint = min(cluster_score, track_score)   # 两层都可用时
score == 1.0 ⟺ 两层都完美连续 + 恒定速率
```

### au 主判据（mp4）
`hevc_au_scan_blind` 盲扫 pic_timing SEI，`au_score` 零坏差（score==1.0，样本≥8）→
直接通过（比 POC 的 256 帧回绕 + B 帧锯齿容忍更强）。au frozen/样本不足/判死 →
回退 POC 锯齿判据。

## 判据可靠性（实施前验证）
- 正确 colmap：cluster/track/au 三层均须 score=1.0；
- 交换数据列：cluster 非单调 或 track 差分众数破坏 或 au 乱序 → 任一层 <1.0 即判死。
- 保护：样本不足时该层不参与（不误杀短文件）；frozen au 回退 POC。

## 源数据安全
全程只读（`RawDevice` GENERIC_READ），不写任何源盘。

## 判别力验证（tools/verify_joint_tc.py，只读物理盘）

| 分支 | 文件 | 正确 colmap | 交换 col0/1 |
|---|---|---|---|
| mkv 联合 TC | 501（au frozen 的 mkv） | joint=**1.0000**（cluster=1.0 + block 音频 mode=21 得分=1.0） | insufficient → 判死✓ |
| mp4 au 主判据 | 500 | au n=468 **score=1.0000** | n=421 score=0.9286 → 判死✓ |

补充调试（debug_mkv_scan.py）：mkv_tc_scan 必须从 EBML Segment 数据起点（buf+52）
起步——从 byte 0 会把 Segment 的未知 size VINT 当作超界而提前 break。chain_anchor
的 `pending` 是 mkv_chain 给出的流内合法元素边界，等价于段内起点，不受影响。

## 实施结果（2026-11-19）

- 代码：`stream_bind.py` 新增 `mkv_tc_scan`/`_tc_rate_score`/`mkv_tc_joint_score`；
  `chain_anchor.py` mp4 分支 au 升主判据 + frozen/样本不足回退 POC，mkv 分支接入联合 TC。
- 修正：cluster 层不能用"速率恒定"——簇间隔=GOP 时长随关键帧分布变化（实测 3307/4053ms），
  只要求完美连续（全正差分、≤30s）；恒定速率只施加于 SimpleBlock 音频层（众数±1）。
- 重跑 chain_anchor：结果与升级前**完全一致**（27 组 / 27 E，需求覆盖 93/155）——
  新判据未误杀任何有效组（无回归），也未新增绑定。诊断显示瓶颈在**候选范围**
  （预测 top-6 + phys±8，`cands=5`）与 `single-group-file`(124)/`A-unbound`(8)，
  而非判据强度。判据升级的价值在于**提高每次判定的可靠性**，为后续放宽候选范围打基础。
- ⚠️ 重要陷阱：chain_anchor 重跑会用自身逻辑**覆盖** group_maps_chain.json，
  冲掉手工修正的组 66（E11708）colmap（col0/4 交换）。本次重跑后已重新应用该修正
  到 chain.json + recheck.json，并按 extract_session 合并逻辑确认 E11708 四文件 au=1.000。
  后续每次重跑 chain 后都须重新校验组 66。
- 状态：合并全部来源后已绑定 E **105/155**，未绑定 50（不变）。

## 后续方向
真正要增加链绑数量，需放宽候选范围（top-6/phys±8 → 更大邻域或全盘反查），
并解决 single-group-file（文件不跨组、无边界可走）与 A-unbound（前向依赖）问题。
判据强度已就绪，可作为放宽候选后的裁决保障。
