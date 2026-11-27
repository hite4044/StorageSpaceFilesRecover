# 任务：SEI pic_timing au_cpb_removal_delay 判别器

## 背景 / 发现

用户在 HEVC 码流中发现每帧一个 `NAL_SEI_PREFIX`（payload type=1 pic_timing），
其中 `au_cpb_removal_delay_minus1` **逐帧严格 +1**——一个比 POC 强得多的解码序计数器。
根目录提供了 hevcesbrowser 工具与三份同类样本流（`Action3` / `Minercraft_Record` 为待恢复文件
同类，`Screen_Record_108000_frames` 为对照）。

## 机理（标准 + 实测）

### pic_timing SEI 语法（H.265 Annex D.2.3 / E）

```
pic_timing( payloadSize ) {
  if( CpbDpbDelaysPresentFlag ) {
    au_cpb_removal_delay_minus1   u(v)     // v = au_cpb_removal_delay_length_minus1 + 1 (SPS VUI)
    pic_dpb_output_delay          u(v)     // v = dpb_output_delay_length_minus1 + 1
    ...
  }
}
```

- 位宽 **不是固定的**，由 SPS VUI 两个字段决定；本项目样本实测
  `au_cpb_removal_delay_length_minus1 = 15` → **u(16)**（两字节），`dpb_output_delay_length_minus1 = 7` → u(8)，
  payload 恰 3 字节，尾部 rbsp 对齐位 `0x80`。
- `au_cpb_removal_delay`：当前 AU 的 CPB 移除时刻相对 HRD 基准，**按解码序**；
  恒定帧率下相邻 AU 恒定 +1 → 等价于**解码序帧计数器**。
- `pic_dpb_output_delay`：显示延迟，与 POC 对应（POC 大 → dpb 大），可作辅助校验。

### 实测验证（tools/sei_pic_timing.py）

三样本中段窗口 au_cpb_removal_delay_minus1 递增情况：

| 样本 | 窗口 | 帧数 | +1 连续率 |
|---|---|---|---|
| Action3 (827MB) | 0x8000000 | 19 | **18/18** |
| Action3 | 0x19000000 | 16 | **15/15** |
| Minercraft (629MB) | 0x0 | 267 | 265/266 |
| Minercraft | 0x8000000 / 0x19000000 | 234/287 | **233/233, 286/286** |
| Screen_Record (666MB, 108000帧) | 0x0 / 0x8000000 / 0x19000000 | 3077/15/22 | 3075/3076, **14/14, 21/21** |

**唯一例外**：流开头 IDR 帧与其后第一帧共享 au=0（HRD 初始化区），此后全程严格 +1。

### 与现有判据对比

| | POC lsb | Timecode (MKV) | **au_cpb_removal_delay** |
|---|---|---|---|
| 回绕周期 | 2^8=256 帧 ≈ 8.5s | 不回绕（绝对 ms） | **2^16=65536 帧 ≈ 36min** |
| 解码序锯齿 | 有（B 帧重排 ±重排深度） | — | **无（严格单调）** |
| 每帧密度 | 每帧（在 slice header 内） | 每簇/每块 | 每帧（独立 SEI NAL） |
| 容器依赖 | 无 | 仅 MKV | 无（MP4 mdat 内同样存在） |
| DJI 30min 文件 | 回绕 ~210 次 | — | **单文件不回绕** |

**结论**：对 DJI（30fps CFR、单文件 ≤30min），au delay 是一个**不回绕、无锯齿、
每帧 +1 的解码序号**——错列一个 256KB 块（≈1-2 帧）即产生非 ±1 跳变，
2-3 个 SEI 样本即可判死一个错误排列；跨组边界直接线性比较（无需回绕处理），
比 MKV Timecode 更强且适用于 MP4。

### MP4 内验证（326_...mp4, 2766MB）

`find_mdat_start + probe_length_size` 后直读 mdat：前 6 个 NAL 中 3 个 SEI，
pic_timing 解析成功，au = `[0,0,1]` 与 AnnexB 样本完全一致。
（简单遍历在 NAL 6 处断链——DJI mdat 内混有非 H265 数据轨，需走 `nal_chain`
的 resync 机制，这是集成的关键点。）

## 过程（实现）

1. `tools/sei_pic_timing.py`：AnnexB 解析器（BitReader / unescape_rbsp / pic_timing
   u(16)+u(8)），三样本窗口验证。
2. hevcesbrowser（`-i 输入 -o 输出`，文本模式）交叉验证 NAL 边界与 SPS VUI 参数；
   注意其**不展开** pic_timing payload 内部字段，必须自行解析。
3. 集成（待做）：
   - `stream_bind.nal_chain`：遍历循环中遇 type39 SEI → 解析 au，纳入链判据；
   - `recheck_score1.strong_verify`（mp4 分支）：POC 之外并行采样 au 序列，
     +1 连续率作强判据（替代 h265-only 限制，h264 不适用）；
   - `chain_anchor.check_candidate`：跨组边界用 au 绝对值线性比较（不回绕）。
4. 健壮性：位宽从 SPS VUI 读取不可行时（mdat 内无 SPS 引用），先探测
   `au_cpb_removal_delay_length_minus1` 的常见值 {15, 23, 31}（u(16)/u(24)/u(32)），
   取使 +1 链最长者；payload_size 与 (v_au+v_dpb+7)//8 一致作为二次校验。

## 成果（集成实施）

### 集成实现
- `stream_bind.py` 新增：
  - `parse_pic_timing_nal`：PREFIX_SEI(type39)→pic_timing→(au, dpb)，含
    emulation prevention 去除；
  - `hevc_au_scan`（链式+resync 版，实测 DJI mdat 每帧夹杂数据轨、resync 每帧一次
    且上限 64 次——64MB 仅采 8 样本即断，**弃用**）；
  - `hevc_au_scan_blind`：**盲扫版**（最终采用）——pic_timing NAL 特征四重校验
    （length==8 / NAL 头 `4E01` / ptype=1+psize=3 / 尾字节 0x80），误报率 ~2⁻²⁴，
    不依赖链连续性，杂轨/错位无影响；
  - `au_score`：+1 连续率；容忍 VFR 重复 0 / 跳 2-3；**回绕仅认可 65535→0**
    （乱序 8→7 的差值 65535 不得误判为回绕，须校验 a 在高端）；全 65535 → frozen 回退。
- `recheck_score1.strong_verify`（mp4 h265 分支）：au 优先（score≥0.95 且样本≥8 →
  强通过；<0.95 → 判死不回退），frozen/样本不足 → POC 兜底。

### 校准与修正（全量 recheck 重跑）
| 文件 | verify(旧) | au 样本 | score | 判定 |
|---|---|---|---|---|
| 500 | B✓ | 468 | 1.000 | ✓ 通过 |
| 502 | 修复后 | 450 | 1.000 | ✓ 修复确认 |
| 501/504 | B✓ | 135/89 | **frozen**（头部即全 65535，编码器配置差异，非损坏） | ✓ 正确回退 |
| 326 | B✗ | 28 | 0.741（4 处 ±1 乱序） | ✓ 检出 v2 修复后的**残余错块** |
| 58 | B✗ | 35 | 0.588（大跳变） | ✓ 检出错列 |

灵敏度（500 上交换相邻块）：1 对 0.993 / 2 对 0.989 / 4 对 0.980 / 8 对 0.955
→ 阈值 0.95 可靠区分真实错列（120 排列全错时远低于此）。

### 重大修正：3 个 A✗B✗ 文件完全修复
recheck 全量重跑发现 **3 个修正**（此前 0）：E11512/E11516/E11844 的原 colmap 被
au 判死（轻微错列，POC 因 256 回绕+锯齿容忍而漏检），换排列后 au 完美。
用修正 colmap 重提对应文件：

| 文件 | 修复前 | au 重提后 | ffprobe/ffmpeg |
|---|---|---|---|
| DJI_20260720204141_0068 (1115MB) | A✗B✗ | 1082 样本 score=1.000 | **A✓B✓** |
| DJI_20260720205432_0069 (754MB) | A✗B✗ | 1041 样本 score=1.000 | **A✓B✓** |
| DJI_20260723110301_0001 (321MB) | A✗B✗ | 261 样本 score=1.000 | A✗（moov 尾缺失——尾组未绑定，数据区已修好） |

**POC 漏检、au 检出的错列实证**：POC 的 256 帧回绕 + B 帧锯齿容忍使轻微错列
通过 `frames≥20 && pscore≥0.8`；au 的 65536 帧无锯齿计数器一次检出。

### 冻结行为（用户观察证实）
Screen_Record 尾部（@660MB）2402 帧 au 全部冻结 65535、dpb 仍波动——
au 到 u16 满值**饱和冻结而非回绕**。待恢复 DJI 文件 ≤54000 帧 < 65536，
单文件内不冻结；判据已内建 frozen 识别与 POC 回退。


## 追加任务（已拆分）

- **MKV 块级 timecode 判据**（SimpleBlock rel_tc 流序差分）、rejected 闭环
  （判死组信任度清零）及 497/068/069/0001 修复成果 → 独立文档：
  `docs/任务-块级tc判据与rejected闭环.md`。
- **未绑定组的列映射重建**（13,701 个新 XOR-0 组合、全 GPU 枚举、492 完全修复）→
  独立文档：`docs/任务-未绑定组建列映射.md`。

### chain_anchor 跨组边界接入 au 判据（本次完成）

- `walk_boundary`：从 A 组尾部 16 行盲扫 au（`hevc_au_scan_blind`），
  将 `last_au` 加入边界状态 dict（mkv/mp4 通用）；
- `check_candidate` mkv 分支：在原 Timecode 判据之后增加 au 终检——
  拼装 buf 的 au 序列须 `au_score==1.0`（零坏差、乱序/大跳变即判死），
  且 `aus[0]` 与 `last_au` 线性续接（差值 ≤8 帧；frozen 例外不判死）；
  `mode_au!="normal"`（frozen/样本不足）时不介入，交由 Timecode/POC 层。
- 判别力验证（`tools/verify_chain_au.py`，只读物理盘）：
  | 文件 | colmap | au 样本 | score | 判定 |
  |---|---|---|---|---|
  | 500（au 正常） | 正确 | 468 | 1.000 | ✓ 通过 |
  | 500 | 交换 col0/1 | 421 | 0.929 | ✓ 判死 |
  | 501（au frozen） | 正确 | 453 | frozen | 正确回退（交 Timecode 层） |
  | 501 | 交换 col0/1 | 416 | frozen | 正确回退（不误杀） |
- 至此 au 判据覆盖：**recheck 列消歧 + chain 跨组边界**两条路径。

## 本次重跑 chain 绑定与修正（2026-11-19）

用户要求"重新跑一次虚拟组 E 的绑定，看看效果"。过程与发现：

### 问题：严格 au 门槛 `s_au==1.0` 误杀 11 组
- 首版 chain 接入 au 时用"buf 内全程零坏差"硬门槛；重跑只得 **14 组**（旧版 25 组），
  丢失 11 组（E11568/11584/11588/11592/11608/11640/11668/11672/11684/11688/11692）。
- 根因（tools/diag_killed.py 实测）：`buf` 从**组行 0** 拼装，可能跨越多个文件；
  每个文件边界 au 归零 → 1 个坏差分 → 全局 score 降到 0.78~0.91 甚至 frozen。
  但这 11 组的**最长 +1 段**普遍 9~342（frozen 组全 65535），说明列映射本身正确，
  只是被文件边界拖低全局分。
- 校准（tools/calib_run.py）：正确 colmap 最长段 467，交换 col0/1 的错列仅 38。

### 修复：au 降为弱 sanity check
- `stream_bind.au_longest_run(aus)` 新增：返回最长连续 +1 段长度（容忍文件边界断点）。
- `chain_anchor.check_candidate` mkv 分支：硬门槛 `s_au!=1.0 → continue` 改为
  `len(aus)>=8 且 longest_run<8 → continue`。强判别仍由 mkv_chain/Timecode 承担。
- 重跑结果：**27 组 / 27 E**（比旧版 25 还多 2），需求 E 覆盖 **93/155**（此前 66）。
  新增 E11136/11140/11572/11576；无旧 E 净丢失（重跑两次结果一致）。

### 修正组 66（E11708）错误 colmap
- 该组被 recheck 判死（`orig-strong-fail`），但 chain 仍绑它（唯一覆盖 E11708 的组）。
- tools/verify_g66_swap.py 实测 4 文件：chain colmap au 0.944~0.958，
  **交换 col0↔col4 后全部 1.0000**（样本 47/720/637/848，最长段 46/719/636/847）。
- 已在 `group_maps_chain.json` + `group_maps_recheck.json` 中修正：
  组 66 的 colmap 交换 col0/4，从 recheck `rejected` 移入 `solved`（score=6）。
  tools/verify_g66_merge.py 按 extract_session 合并逻辑复验：4 文件全部 au=1.000。
- 备份：`group_maps_chain.pre_g66fix.bak.json` / `group_maps_recheck.pre_g66fix.bak.json`、
  `group_maps_chain.pre_aufix.bak.json`。

### 新增工具
`tools/diag_g66.py` / `diag_g66b.py` / `diag_killed.py` / `calib_run.py` /
`verify_g66_swap.py` / `verify_g66_merge.py`（均只读物理盘）。

## 当前状态（2026-11-19 复核）

- 已删除文件占用的虚拟组 E：**155 个**；chain 绑定 **27 组/27 E**；合并全部来源后
  已绑定 **92 个**、未绑定 63 个（tools/final_status.py，合并 solved/tail/pocfix/
  chain/recheck/e11376/rebuild，rejected 清零）——较修复前 81 提升 11 个。
- 两个判据均已集成到 `recheck_score1.strong_verify`：
  - **hevc au_cpb_removal_delay**（本文档）：mp4 h265 分支优先，mkv 分支为第二层；
  - **MKV 块级 Timecode**（独立文档）：mkv 分支第一层（`mkv_block_tc_scan` +
    `block_tc_score`，音频 track 流序差分），au 为第二层，POC 兜底。
- `chain_anchor` 跨组边界接入 au 线性比较 + block_tc：**已完成**（见上）。
- 492（会话最初报告的文件）:**已完全修复**——au 2,401 样本零坏差，
  ffmpeg 全片解码 0 错误（详见 `任务-未绑定组建列映射.md`）。

## 交付物

- `tools/sei_pic_timing.py`（AnnexB 验证器）
- `tools/stream_bind.py`（`parse_pic_timing_nal` / `hevc_au_scan_blind` / `au_score` /
  `mkv_block_tc_scan` / `block_tc_score`）
- `tools/recheck_score1.py`（三层判据集成）
- `docs/任务-sei-au-delay判别.md`（本文档）
- 关联文档：`任务-块级tc判据与rejected闭环.md`、`任务-未绑定组建列映射.md`
