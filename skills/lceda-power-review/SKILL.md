---
name: lceda-power-review
description: >-
  面向嘉立创 EDA 专业版 CLI 的规则驱动电源与基础硬件设计审查。
  仅当用户明确要求“电源设计审查”“检查这块板的电源余量”或明确调用
  lceda-power-review 时使用；不自动触发。
---

# LCEDA Power Review

用确定性规则审查真实 `.eprj3` 工程。模型负责理解需求、解释证据和提出受控方案；数值计算、规则状态、写入与复验由本地命令行引擎完成。

## 硬约束

1. 只使用 `lceda-pro` CLI。先运行 `power-review cli doctor`，再选择唯一存活会话。
2. 真实读取和写入必须使用 `power-review cli ...`。CLI 不可用、版本不符、会话不唯一或工程身份不明时停止，不静默回退。
3. 不从网络名称猜测电压、电流、热阻、额定值或最高结温。缺少关键事实时保留 `UNKNOWN`，向用户询问或要求提供可追溯数据手册。
4. 不自动布线，不自动布局，不绕过用户批准写入工程。
5. 只有用户确认具体修改对象、修改前值和修改后值后，才能使用 `--confirm`。
6. `UNKNOWN` 不是通过。退出码 `0` 仅表示没有 `FAIL` 或 `UNKNOWN`；`1` 表示有失败，`2` 表示有证据不足。

## 工作流

### 1. 确认 CLI 与工程

```powershell
$env:PYTHONPATH = "src"
python -m lceda_power_review cli doctor
python -m lceda_power_review cli sessions
```

要求 `connected=true` 且目标会话唯一、状态为 `alive`。在赛事和本项目的真实验证中，工程应处于半离线或离线模式。

### 2. 建立设计意图

从用户明确输入和可追溯资料中建立 `intent.json`，至少包含：

- 输入电压最小/标称/最大值。
- 各电源轨目标电压、负载电流和最坏工况。
- 环境温度、铜厚、允许压降和制造限值。
- 需要聚合审查的串联电源路径及对应电流预算。
- 有来源的器件补充参数。

不补写未知字段。参考格式：
`examples/eprj3/power-review-real-board.review.json`。

### 3. 读取真实工程并审查

```powershell
python -m lceda_power_review cli audit `
  --intent <intent.json> `
  --project-dir <project.eprj3-directory> `
  --normalized-output <normalized.json> `
  --snapshot-output <snapshot.json> `
  --json
```

报告和解释必须保留：

- 规则编号、状态、摘要和原因。
- 输入值、单位、公式和余量。
- 缺少的证据与尚不能签核的范围。
- CLI 版本、项目 UUID、工程树哈希和官方 DRC 结果。

### 4. 提出受控修改

把 `FAIL` 或可操作风险转成具体修改项。每项写明：

- 绑定规则和目标网络/对象。
- 修改前值、修改后值和单位。
- 预计改善与可能的副作用。
- 所需复验规则及完整 DRC。

在用户明确批准前只展示计划，不调用写入命令。

当前仅实现一个受控动作：修改指定网络全部铜线宽度。

```powershell
python -m lceda_power_review cli apply-width `
  --session <session-id> `
  --net <net-name> `
  --width-mil <approved-width> `
  --confirm
```

只有用户已经批准该网络和具体宽度时才加 `--confirm`。其他修改应先交给设计者或在实现专用受控命令后再执行。

### 5. 重新读取并复验

修改后重新执行第 3 步，不沿用旧快照或旧报告。至少核对：

- 修改对象的实际值已变化。
- 原失败规则的计算结果和状态。
- 其他适用规则是否受影响。
- 官方 PCB DRC 是否通过。
- 工程树哈希和修改前后证据是否保存。

最后用中文说明改动、数值改善、DRC 和仍未解决的 `UNKNOWN`。

## 当前基础能力

- PowerRule：LDO 电流、压差、结温，电感电流，器件降额，走线压降，过孔载流。
- USBGuard、BootPin、LayoutPolicy、FabPolicy 和 RuleCompiler。
- 真实 CLI 读取：工程信息、JLCEDA 网表、BOM、PCB 器件/焊盘/铜线/过孔与 DRC。
- 唯一写入：经确认的网络走线加宽及修改后 DRC。

未实现的真实功能必须说明为未实现，不得根据构造案例推断。

