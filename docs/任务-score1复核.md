# 任务：score=1 弱绑定组跨块强判据复核 + 视频验证扩展

## 背景 / 问题

文件 `492_...实况 2026-01-24 19-45-30.mkv`（708MB，落在单组 E=11128）用 ffmpeg 解码时
报大量 EBML 长度非法 / HEVC POC 找不到参考帧，只有前十几帧能播。诊断发现：

- 该组 E=11128 被 12 个 score=1 候选同时认领，colmap 各不相同；
- 文件头起始 rin=223，流序首块落在 col2=[191,889]，12 个候选 col2 全相同
  → 所有候选头块"看起来正确"，score=1 弱判据失去判别力；
- 已导出文件强判据实测：`mkv_poc_score` → `blocks=7 frames=0 pscore=0`；
  正常样本 → `blocks=540 frames=537 pscore=1.0`。判别器有效。

统计：score=1 组 45 个 E / 59 组，全部有视频头锚定；2 个 E 多候选歧义。
绑定置信度分布中 52 个 score=1 占多数——弱绑定是系统性疑点。

另：`verify_av.json` 原仅覆盖 72/125 视频，且 B 指标只解前 2 秒——覆盖缺口掩盖了真实失败率。

## 机理

score=1 来自 `solve_bind.phase_c`，判据是头块内 POC 采样或尾 slack 全零，
二者都可能在错列上偶然成立：

- 头块所在列由 `data_cols(rin_h)[0]` 决定，该列 slab 由 magic 索引固定，
  共享该 slab 的候选头块一致 → 无判别力。
- 尾 slack 错列尾块恰为全零的概率不低 → 假阳性。

强判据必须跨块。两条路径：
1. **POC 连贯**：拼装文件前 16MB，mkv 用 `mkv_poc_score` / mp4 用 `hevc_poc_score`，
   真排列 `frames≥20 且 pscore≥0.8`，错排列跨入第二块即断（frames≈0）。
2. **moov-tail COMMENT 签名**：这批 mp4 的 moov 尾部含固定编码参数串
   `-preset p5 -tune uhq -cq 25 ...`（`©cmt` box），距 EOF 固定 162/175 字节，
   与文件大小无关。正确列映射下该签名在组装的尾部流中完整出现。对 h264 /
   双视频轨 / moov 在尾部的文件（POC 判据失效）尤其有效。

## 过程（实现）

1. `tools/recheck_score1.py`（API `run(progress_cb)`，供 GUI 调用）：
   - 收集 score≤1 组按 E 分组；同 E 全部候选 colmap 纳入。
   - 每候选 × 非锚列全排列 × 组内全部视频：先试 POC，失败再试 COMMENT 尾签名。
   - 输出 `tools/out/group_maps_recheck.json`。
2. 诊断脚本（保留作证据）：`diag_492_perm2.py`（导出文件全排列）、`diag_control.py`
   （对照实验）、`diag_try15.py`（15 个含头块 slab 的 XOR-0 组全排列）、
   `diag_comment_tail.py`（COMMENT 判别）、`diag_recheck11128.py` 等。
3. `tools/extract_session.py`：并入 recheck 结果，信任度 95（高于 chain 92 / tail 90）。
4. `tools/verify_av.py`：解码窗口 2s → 20s，覆盖全部视频。

## 成果

### 复核结果（strong verification）
- **40/42 通过，0 修正**（POC 33 组 + COMMENT 尾 7 组）。绝大多数 score=1 弱绑定
  其实是**正确**的——之前的乐观结论在"列映射正确性"维度成立。
- 唯一未决：**E=11128（文件 492）**。深度诊断确认它不是列映射错误：
  - 对照实验证明组装方法正确（501 号用同法组装得 frames=133/ps=1.0）；
  - 15 个含头块 slab 的 XOR-0 组 × 24 排列全部 POC=0；
  - 头块 slab=(191,889) 经 magic 索引确认含正确 EBML 头，但其配对 slab 内的数据
    无法解出任何帧 → **该组配对数据已损坏 / 被覆盖，非算法可修复**。
  - 组内另 4 个 mp4 头魔数在索引中全部缺失，佐证该组数据大面积不可用。

### 用户 COMMENT 线索的价值
- 实现了第二条强判据，使 7 个 POC 失效的 moov-tail / 双轨 mp4 组获得确认；
- 关键洞察：E11336 等组的多个候选仅校验列不同、数据列一致——COMMENT 无法也不需
  区分校验列（数据重建等价），故这些文件本就正确。

### 视频验证扩展（全量、20s 窗口）
- **全部 125 个视频**（原仅 72）。
- 结果：**77 A✓B✓ / 19 B✗ / 29 A✗**。
- B✗ 从旧报告的 1 升到 19，主因是**覆盖缺口被填补**（53 个从未验证的文件，
  含 492、503/506/516/520 Minecraft、多个 DJI 与回收站 mp4）——
  非 20s 窗口造成：抽测 492 在 2s 时已有 34 行错误。
- 分类：mkv 6 / DJI mp4 7 / 回收站 mp4 6。
- 修正了此前"B✗ 仅 1、均 DJI"的错误结论——那是在 72 文件子集 + 2s 窗口下的假象。

## 追加：DNG 重跑（收获 16 个新文件）

复核后用户要求"只重跑 DNG"。分析发现 scan 有 105 个 DNG，磁盘仅 42 个：
63 个未导出中，**17 个属于 E11376**（1 个已在 done），其余 46 个组未绑定。

根因：E11376 原绑定 gi1337 是**错误 colmap**——slab (191,1352) 重复占据 col0/3/4，
`head_ok` 判据拒绝 → 这些 DNG 被跳过。

修复：新建 `tools/solve_e11376_light.py`，用 16 个 DNG 的头魔数 slab 做列锚
（每列投票完全一致，无歧义），得到正确 colmap：
```
col0=(1,1190) col1=(192,1248) col2=(193,1123) col3=(2,1201) col4=(191,1352)
```
6/6 头魔数验证通过，输出 `group_maps_e11376.json`，并入提取器（覆盖 gi1337 错绑）。

重跑结果（`launch_extract_dng.ps1`，会话续跑机制保证只处理未完成文件）：
- **16 个 E11376 DNG 全部以 100% 覆盖导出**；
- 全部大小与源文件精确匹配，TIFF 头 + IFD@8 有效，PIL `verify()` 16/16 通过。
- 磁盘 DNG 从 42 → **58**。

注：环境变量 `RECOVER_EXT=dng` 未穿透 `Start-Process -Verb RunAs`，本次实际是全量续跑
（会话已完成的 356 个自动跳过），但净新增正好是这 16 个 DNG + 3 个之前未完成的 mp4。
`extract_session.py` 已加 `RECOVER_EXT` 过滤（供后续非提权直跑用）。

### 追加 2：全部 DNG 重提与修正（用户要求"曾经提取的 DNG 也重新提取"）
用修正 colmap 独立重提 E11376 全部 42 个 DNG 到 `recovered_dng_v2\`，与旧文件逐一比对：
- **25 个哈希改变**：旧版用了错误 colmap（重复 slab），RAW 区（512KB 之后）是错列数据；
  新版用 5 个互异 slab 的正确 colmap（XOR-0 两行均通过）→ **已用新版替换主目录中的 25 个**。
- 16 个哈希相同（此前已用修正绑定提取的那批）；1 个无旧文件。
- 校验：替换后 25/25 md5 匹配；主目录 **83 个 DNG 全部 PIL 可解码**（含此前漏提的）；
  结构 tag（160×120 / JPEG 压缩 / StripOffsets）新旧一致——缩略图在首块（正确），
  差异只在 RAW 传感器数据区，新版为正确列映射产物。
- `recovered_dng_v2\` 保留 42 个重提副本作对照证据。

### 追加 3：全量重提（用户要求"其他所有文件也重提"）
- 先扫描全部 107 个绑定组：重复 slab 非法组 0（E11376 已修复）。
- `extract_session.py` 加 `RECOVER_ALL` 模式（独立目录 + 空会话），全量重提 484 个到
  `recovered_all_v2`。中途 D 盘写满（293GB→满），完成 374 个。
- 流式对比 365 个可比对文件：**299 相同 / 66 不同**，其中 23 个是磁盘满产生的空文件；
  **43 个真实差异**已用 v2 正确版（信任度排序的 E→组选择）覆盖回主目录。
  差异以 E11376 DNG（25 个，已修）、跨组 DJI mp4 / Minecraft mkv 为主。
- 修复过程中的坑：① 独立重提脚本用插入序而非信任度排序选组，导致 326/500/58 等跨组文件
  写错——已从 v2 权威版恢复；② 502/503 被磁盘满截断（3.4/4.1GB 写成 1.1GB/647KB），
  用信任度排序脚本按完整大小重提，POC 校验 447 帧 ps=1.0 / 76 帧 ps=0.96 通过。
- 最终：主目录 373 文件全部完整（无截断），v2 目录已清理。
- 备份：视频用 7-Zip `-tzip -mx=1`（最低压缩、喂饱机械盘）打包到 G 盘
  `旧盘-终末地\Recovery_R_backup.zip`，96GB→39.89GB。
  首次 `-mmt=8` 校验发现 4 个文件 CRC 失败（442/511/520/63，源文件本身完好），
  判定为 7-Zip 多线程 ZIP 写入竞态 → 用 `-mmt=1` 重建以消除。

## 交付物

- 新增 `tools/recheck_score1.py`、`tools/out/group_maps_recheck.json`
- 新增 `tools/solve_e11376_light.py`、`tools/out/group_maps_e11376.json`
- 新增 `tools/launch_extract_dng.ps1`、`tools/analyze_rerun.py`
- 新增强判据路径（COMMENT 尾签名）与 progress_cb API
- 修改 `tools/extract_session.py`（并入 recheck + E11376、信任度规则、`RECOVER_EXT` 过滤）
- 修改 `tools/verify_av.py`（20s 窗口、全量）
- 本文档
