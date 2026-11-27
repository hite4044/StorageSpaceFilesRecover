# 存储空间已删除文件恢复工具 — 实现方案

## 背景
存储池已接入本机：R: 为 NTFS 卷（198G，标签 "Test Disk(恢复文件)"），其中 `\重大事件` 下有 **437 个已删除文件 / 7 个文件夹 / 约 100GiB**（DiskGenius 已导出清单报告于项目目录，可作为恢复结果对照基准）。虚拟磁盘与两个分区已设只读，成员物理盘未改动。目标：Python 后端 + PySide6 多页 GUI（入口 `main.py`）+ 交互式 CLI（仅全盘恢复）。核心原理：解析 SpacePort 元数据 → 绕过 Windows 抽象层直读物理盘 → NTFS 元数据枚举（含已删除）→ 选择导出。**所有源数据操作均为只读**。

## 文件结构（新建，项目目录当前无代码）
```
StorageSpaceFilesRecover/
├─ main.py                  # GUI 入口
├─ cli.py                   # CLI 入口（逐步问答，仅全盘恢复）
├─ ssrecover/               # 后端包（零 Qt 依赖）
│  ├─ rawdisk.py            # \\.\PhysicalDriveN 原始只读访问（ctypes, IOCTL几何, 对齐读+重试）
│  ├─ spaceport.py          # SPACEDB/SDBC/SDBB 解析 + Windows 版本自动识别
│  ├─ layout.py             # slab/条带布局数学（parity 旋转、XOR 重建）
│  ├─ virtualdisk.py        # 虚拟盘按需读取器（不落盘组装）
│  ├─ ntfs.py               # 引导扇区/$MFT/属性/runs/目录树/删除检测
│  ├─ engine.py             # 编排：扫描→枚举→导出；双进度回调；错误收集
│  ├─ models.py             # FileEntry / ErrorRecord / ScanResult 数据类
│  ├─ config.py             # 读取参数与遇错规则（dataclass+默认值）
│  └─ errors.py             # 错误码定义
├─ gui/                     # PySide6
│  ├─ mainwindow.py         # QStackedWidget 4 页向导
│  ├─ page_select.py        # 页1：选择池/虚拟盘/分区（标注 R: 对应项）
│  ├─ page_scan.py          # 页2：文件结构扫描（进度+结果树+统计）
│  ├─ page_params.py        # 页3：文件树复选+保存路径+读取参数+遇错规则
│  ├─ page_export.py        # 页4：双进度条+可交互错误列表+详情面板
│  ├─ workers.py            # QThread 把 engine 回调桥接为 Qt 信号
│  └─ widgets.py            # 复选文件树 / 错误表(QTableView) / 双进度组件
├─ tools/
│  ├─ probe_pool.py         # 只读探测：管理员检查 + PowerShell 池参数
│  ├─ dump_metadata.py      # 成员盘元数据 dump（验证解析器）
│  └─ compare_diskgenius.py # 恢复清单 vs DiskGenius HTML 报告比对
└─ tests/                   # layout 公式 / runs 解码 / MFT fixup 单测
```

## 后端关键算法（依据 SSR 实证结论 + 调研）
- **元数据**：成员盘 GPT → 存储空间分区 → 起点 SPACEDB（签名 `PHYSICALD`，0x10 起 `_DLDM_VER_MS` 大端）自动判版本；+256MB SDBC（池 GUID/条目数）；+512MB SDBB：type1 池、type2 物理盘、type3 虚拟盘、type4 slab 映射（虚拟块号/parity 序号/物理盘 ID/物理块号），全部大端。
- **物理定位**：`分区起点 + (物理块号+2) × 256MB`（Win10+；Win8/2012 为 1GB）；条带单元 256KB。
- **布局自动推断**：type4 按虚拟块聚类（条目数=列数；有 parity_seq → parity）；行旋转 `parity_col=(ncols-1-row)%ncols`；dual parity 6 列、校验对每 3 行轮转。与 Windows `Get-VirtualDisk`（NumberOfColumns/ParityLayout/Interleave）交叉验证，不符时用"绕过读 vs \\.\R: 直读"逐字节校准、尝试备选旋转。
- **遇错规则之一：校验重建**——同行单个数据单元不可读时用 P（XOR）列重建；dual parity 的 Q（RS）v1 不做（记错误并按规则处理）。
- **NTFS**：$MFT 逐记录（fixup/属性遍历/$ATTRIBUTE_LIST）→ $FILE_NAME/$DATA/$SI → runs 解码 → 目录树（父引用聚合+孤儿节点）→ 删除判定（in-use 标志）。

## 安全约束
- rawdisk 仅 GENERIC_READ 打开，永不申请写；扇区对齐读+重试。
- 导出目标检查：拒绝写到 R: 或池成员盘所在卷。
- 程序需**管理员权限**运行（实现期先用 tools/probe_pool.py 验证）。

## GUI 四页流程
1. **选择分区**：扫描→池/虚拟盘/分区树（显示列数/parity/interleave，标注 R:）。
2. **文件结构**：MFT 扫描进度→结果树（已删除加标记，大小/时间），统计条。
3. **参数与选择**：目录级联复选、保存路径、读取参数（块大小/重试）、遇错规则（填零跳过/中止该文件/校验重建）、全 0 区检测规则。
4. **导出与错误**：**双进度条**（总体字节+当前文件，含速度/ETA/当前文件名）；可交互错误表（时间/级别/文件/虚拟偏移 LBA/物理盘/物理偏移/错误类型/处理动作，支持排序过滤），点行→详情面板（完整坐标+文件），错误导出 CSV/JSON。

## CLI（仅全盘恢复，逐步问答）
扫描成员盘 → 列出池/空间/分区编号选择 → FS 扫描输出统计 → 询问保存路径+参数（回车=默认）→ 全量导出（所有文件含已删除；终端双进度行）→ 错误汇总并保存 errors.json。

## 错误模型
ErrorRecord：时间/级别/错误码/描述/文件（路径+MFT 引用）/虚拟偏移+LBA/物理盘 ID+名称+物理偏移+LBA/长度/动作/重试次数/附加信息。引擎全程收集，GUI 表格+详情，CLI 末尾汇总+JSON。

## 里程碑与验证
- **M1 环境**：`D:\Python310\python.exe -m venv .venv` + 安装 PySide6；probe_pool.py 确认管理员与池参数（列数/parity/interleave）。
- **M2 元数据+布局**：dump_metadata.py 在真实成员盘验证解析（池 GUID 一致性、条目数与 Windows 参数交叉验证）；单测；校准脚本（绕过读 vs R: 直读比对 $MFT 区域）。
- **M3 NTFS 扫描**：全卷 $MFT 扫描 → compare_diskgenius.py 与 DiskGenius 报告（437 文件/7 目录/大小/mtime）自动比对出差异报告。
- **M4 导出+错误模型**：先小样本（单文件夹）导出并抽样验证（JPEG SOI/MP4 ftyp 签名、大小匹配），再全量。
- **M5 CLI**；**M6 GUI 全流程**；端到端：GUI 选 R: → 扫描（对照 437 文件统计）→ 选 `\重大事件` → 导出到有空间的盘（E:/F:）→ 错误表核验。
- 验证：`python -m pytest tests`；`python tools/probe_pool.py`；`python main.py`（管理员）。

## 已知边界
- Win11 元数据变体尽力兼容（SSR 未覆盖）；未知版本降级并明确报告。
- slab 已被复用写新数据的删除文件导出为新内容，通过可选"Windows 读比对"在错误表标"疑似被覆盖"。
- ReFS 不在 v1（R: 已确认 NTFS）。
- dual parity 的 Q 校验（RS 数学）v1 不实现，P-XOR 已覆盖单列故障场景。