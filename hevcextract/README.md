# hevcextract —— 从尾部 moov 损坏的 MP4 中提取 HEVC 码流

DJI 式封装（ftyp → mdat → moov，moov 在文件尾）的录像若尾部 moov 被截断/损坏，
ffprobe 会报 "moov atom not found" 而无法播放。但 mdat 内是 hvcC
length-prefixed 的 HEVC NAL，与 moov 无关——本工具定位 mdat、抽出全部
NAL 并转为可播放的 **AnnexB 裸流（.h265）**，同时输出结构化验证报告。

判据函数移植自本项目沉淀的 `tools/stream_bind.py`（见
`docs/任务-sei-au-delay判别.md`、`docs/技术路线.md` §3.8）。

## 运行

复用项目根目录 `.venv`（父解释器 `D:\Python310\python.exe`，PySide6 已装），
在项目根目录执行：

```bat
:: GUI（批量）
.venv\Scripts\python.exe hevcextract\main.py

:: CLI
.venv\Scripts\python.exe hevcextract\cli.py <mp4...> [-o 输出目录] [--no-ffprobe]

:: 端到端自测（用 ffmpeg 构造 moov 截断/清零样本，13 项断言）
.venv\Scripts\python.exe hevcextract\tests\selftest.py
.venv\Scripts\python.exe hevcextract\tests\gui_smoke.py
```

文件级工具，**不需要管理员权限**。

## 处理流程

1. **mdat 定位**：走头块 box 链（支持 64-bit largesize、size==0），链走不通时
   退化为 `mdat` 签名搜索；提取终点 = min(声明终点, 合法 moov 起点, 文件尾)。
2. **moov 诊断**：在预期位置（mdat 起点 + 声明 size，含头长换算）及尾部 8MB
   搜索 moov，递归验证 box 嵌套自洽（mvhd/trak/mdia/stbl…），报告
   intact / truncated / damaged / missing。
3. **参数探测**：mdat 起点后 4MB 内多偏移搜索 lengthSize（4/3/2）与
   codec（h265/h264，覆盖 DJI "mdat+4 才有第一个长度前缀" 的特性）；
   length-prefixed 失败时尝试 AnnexB 模式。
4. **流式提取**：64MB 读窗 + 未完 NAL 跨窗携带，不整载大文件；沿 NAL 链逐个
   写 `00 00 00 01` 起始码。链断三级恢复：pic_timing SEI 特征锚定（C 级 find）
   → 4KB 字节步进 → 倍增步距重锚定探测；全部跳接事件记录在案。
5. **参数集借用（关键）**：DJI 的 VPS/SPS/PPS 常只存在于被覆盖的 moov(hvcC)
   中，带内无 SPS 的裸流播放器无法初始化（ffprobe 报 "PPS id out of range"、
   宽高 0x0）。当探测头未发现流内 SPS 时，工具自动在**输入文件同目录**搜索
   moov 完好的同批次 MP4，从其 hvcC 抽出 VPS/SPS/PPS 注入流头
   （可用 `--no-borrow-params` / GUI 复选框关闭）。
   **实测：53 号 DJI 文件借 52 号的 hvcC 后，从"0x0 无法播放"变为 ffprobe
   识别 3840x2880、NVDEC 全流解码 15646 帧**。
6. **验证**：pic_timing au 判据（au_score / au_longest_run）、POC 采样评分、
   流内 SPS 解析（分辨率/位深/log2_max_poc_lsb）、ffprobe 校验输出
   （宽高为 0 视为失败）。

## 输出

- `<原名>_hevc_stream.h265`（h264 则 `.h264`）——AnnexB 裸流
- `<原名>_hevc_stream.report.json` —— 完整报告

报告关键字段解读：

| 字段 | 含义 | 健康值 |
|---|---|---|
| `moov.status` | moov 诊断 | 损坏文件应为 truncated/damaged/missing |
| `frames` / `idr` | VCL NAL 计数 / IDR 计数 | 与 ffprobe 解码帧数一致（±尾帧） |
| `au.score` / `au.longest_run` | pic_timing au 判据 | 正常流 =1.0，run≈帧数 |
| `poc.score` | POC lsb 小步进占比 | ≈1.0（注意 au/POC 对 d≤3 有容忍） |
| `resyncs` / `gaps` | 小跳（音轨交错）/ 大跳重锚定 | 音频流 resyncs>0 属正常 |
| `gap_events` | 每次跳接的 (偏移, 跳过字节, 方式) | 数据缺失区会体现在此 |
| `params_source` / `params_injected` | 参数集来源（in-band / 借用的文件名） | 有值且 ffprobe 宽高非 0 |
| `ffprobe` | 输出裸流校验 | ok + 宽高非 0 |

**注意**：`au`/`poc` 判据源自"256KB 块错列"场景（错列造成大跳变），
对均匀隔帧丢失的 d=2 差分有容忍——帧数完整性以 ffprobe/解码计数为准。

## 已知限制

- mdat 内混有**多个视频轨**时提取的是主链流（resync/gap 会显著升高）；
  判据库对双轨场景本无判别力（见 docs）。
- 音轨数据不写入输出（resync 跳过）；音频恢复不在本工具范围。
- 帧跨 mdat 终点被截断时记 `truncated_tail`，该尾帧不写出。

## 目录

```
hevcextract/
  main.py / cli.py      入口
  core/                 mp4 定位 · NAL 判据 · 流式提取 · 验证
  gui/                  PySide6 主窗口 · Worker 线程（仿根 gui/ 约定）
  tests/                selftest（造样本+断言）/ gui_smoke / out 产物
```
