---
name: lceda-power-review
description: >-
  面向嘉立创 EDA 专业版 CLI 的规则驱动电源与基础硬件设计审查。
  仅当用户明确要求“电源设计审查”“检查电源余量”或明确调用
  lceda-power-review 时使用；不自动触发。
---

# LCEDA Power Review

用真实 `.eprj3`、页级器件证据卡和确定性物理模型审查电源设计。模型负责理解需求、整理证据卡草稿、解释结果和规划受控方案；数值判定、写入和复验由本地引擎完成。

## 硬约束

1. 只使用 `lceda-pro` CLI。先运行 `power-review cli doctor`，再选择唯一存活会话。
2. 不从网络名、经验或模型记忆猜额定值。半导体常数必须有制造商、文档号/修订、页码和章节；缺失时保持 `UNKNOWN`。
3. 模型可联网查官方数据表并生成证据卡草稿，但必须保留原文出处和适用条件；未经核实不能自动成为 `PASS`。
4. 不自动布线、不自动布局、不绕过用户批准写入工程。
5. 修改按风险分级。低风险且已实现专用命令的修改可在用户确认后执行；拓扑、补偿和高风险器件替换只生成方案。
6. `UNKNOWN` 不是通过。退出码 `0` 只表示没有 `FAIL` 或 `UNKNOWN`。

## 工作流

### 1. 确认 CLI 与工程

```powershell
$env:PYTHONPATH = "src"
python -m lceda_power_review cli doctor
python -m lceda_power_review cli sessions
```

要求 `connected=true` 且目标会话唯一。真实 `.eprj3` 验证使用半离线或离线模式。

### 2. 建立证据与设计意图

输入包括：

- `design-intent/review JSON`：输入范围、输出、负载、温度、铜厚、反馈容差、纹波/压降预算和布局约束。
- `evidence_card_id`：将 TPS563201 等关键器件绑定到内置或新增的页级证据卡。
- 无源器件参数：容值、耐压、ESR、有效容值、纹波额定、饱和/温升电流、DCR 等；缺失字段保持未知。

参考：
`examples/eprj3/power-review-buck-board.review.json`。

### 3. 通过 CLI 提取真实事实

```powershell
python -m lceda_power_review cli audit `
  --intent <review.json> `
  --project-dir <project.eprj3-directory> `
  --normalized-output <normalized.json> `
  --snapshot-output <snapshot.json> `
  --json
```

适配器会：

- 导出 JLCEDA 网表和 BOM。
- 读取真实器件、焊盘、铜线、过孔和官方 DRC。
- 记录 CLI 版本、工程 UUID、会话和工程树 SHA-256。
- 归一化物理单位并保留 EDA 自动网络名。

### 4. 让规则引擎理解拓扑

引擎从真实网表识别 Buck、输入/输出/自举电容、电感、反馈上下电阻和中间网络。不得要求用户先手工把 `$1N8` 等自动网络名改成通用名字。

当前深度能力：

- 同步 Buck 输入范围、UVLO、占空比和限流。
- 反馈分压联合 VFB/电阻容差的最坏输出范围。
- 电感纹波、峰值、RMS、饱和和温升电流。
- 输入/输出电容有效容值、纹波、RMS、ESR 和耐压降额。
- 高/低侧导通、电感 DCR/磁芯、开关、静态和电容 ESR 损耗。
- Rds(on) 温度系数自热迭代、结温余量和效率。
- 电容热环路、SW 铜面积、VFB 长度/间距和跨层返回路径瓶颈。
- 保护器件与负载/故障电流协调。
- 输入/负载/温度、VFB、反馈电阻、电感与电容容差的确定性 corner 包络。
- 软启动平均电流、启动 I²t、掉电可用能量和保持时间。

### 5. 解释并规划修改

报告必须列出：

- 规则编号、状态、公式、输入单位、中间值和余量。
- 证据卡文档号、修订和页码。
- 哪些参数是数据表值、用户声明输入或未知项。
- 对 `FAIL` 的有限修复方案、预计影响及复验集合。

用户确认具体对象和修改前后值后，才执行低风险修改。当前 CLI 通用写命令为：

```powershell
python -m lceda_power_review cli apply-width `
  --session <session-id> `
  --net <net-name> `
  --width-mil <approved-width> `
  --confirm
```

其他器件或布局修改只有在具备可审计、可回退的专用脚本并得到批准后才能执行。

修复候选可用确定性命令枚举：

```powershell
python -m lceda_power_review repairs <normalized.json> --json
```

它可给出 E96 反馈分压、增加输入电容数量、标准铜宽、并联过孔和掉电储能候选。候选只是计划；不得把 `requires_cli_approval=true` 的条目自动写入工程。

### 6. 重新读取并复验

修改后重新执行第 3 步，不复用旧快照。至少核对：

- 修改前后器件/网络/几何差异。
- 原失败规则和所有受影响规则。
- 完整官方 DRC。
- 新的工程树哈希和证据。

真实案例参考：`docs/real-project-evidence.md`。它记录 TPS563201 工程从输入电容有效容值不足到替换为 22 µF/25 V，再通过多工况分析将最大连续输出收紧到 0.4 A、将典型有效容值声明为 13 µF 后的完整复验。

## 当前边界

尚未实现平均小信号环路稳定性、SPICE 自动交叉验证、完整热场/电流场、EMI 和通用事务级器件替换命令。不得把已通过的 Buck 规则解释为这些未实现范围的签核。

