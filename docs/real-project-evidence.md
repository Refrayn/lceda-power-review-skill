# 真实工程验证证据

## 工程来源

验证工程不是赛前项目或外部成品。它由 `lceda-pro 4.1.128` 在赛事期间通过 `DMT_Project.createProject(..., EPRJ3)` 新建，从嘉立创系统库放置以下真实器件：

| 位号 | 器件 | 立创编号 |
|---|---|---|
| U1 | AMS1117-3.3 | C2891839 |
| C1 | 0805 10 µF X5R | C396737 |
| C2 | 0805 10 µF X5R | C396737 |

原理图连接 `VIN_5V → U1 → 3V3`，C1 位于输入，C2 位于输出，GND 使用同名网络连接。原理图保存后官方 DRC 为 0 违规；JLCEDA 网表由 CLI 实际导出。

PCB 通过 CLI 导入真实封装，手动移动到板框内并手工布线。工程包含 16 段物理铜线、2 个真实通孔过孔和完整板框；没有使用自动布局或自动布线。

## 设计意图与证据边界

审查输入见 `examples/eprj3/power-review-real-board.review.json`：

- `VIN_5V` 最坏范围、`3V3` 和 `GND` 范围是明确声明的审查工况。
- `VIN_5V` 串联路径电流 1 A、允许压降 10 mV 是验证场景明确声明的预算。
- U1 输出电压 3.3 V、额定输出 1 A、压差 1.3 V 来自嘉立创系统库器件属性。
- 缺少与工况对应的可靠热阻与最高结温证据时，结温规则保持 `UNKNOWN`。

## 修改前

`evidence/real-project/before-snapshot.json` 保存真实 CLI 原始读取结果，`before-audit.json` 保存规则报告：

- LDO 输出电流：`PASS`，负载和额定值均为 1 A。
- LDO 最坏压差：`PASS`，4.75 V − (3.3 V + 1.3 V) = 0.15 V 余量。
- LDO 结温：`UNKNOWN`，缺少可靠热阻证据。
- `VIN_5V` 压降：`FAIL`。30 mil 铜线等效长度约 20.75 mm，1 A 下估算压降约 13.42 mV，超过 10 mV 预算。
- 官方 PCB DRC：通过。

## 获批的局部修改

唯一修改是把 `VIN_5V` 网络的 4 段铜线从 30 mil 加宽到 50 mil。`applied-width-fix.json` 保存修改前后的真实线宽和 DRC 结果。

该修改不涉及器件、网络、拓扑或其他网络。

## 修改后

`after-snapshot.json` 是修改后重新读取的真实 CLI 证据，`after-audit.json` 是重新计算后的报告：

- `VIN_5V` 压降：`PASS`。50 mil 铜线下估算压降约 8.05 mV，余量约 1.95 mV。
- 官方 PCB DRC：仍为 0 违规。
- 规则统计：`PASS=5`、`FAIL=0`、`UNKNOWN=1`、`NOT_APPLICABLE=15`。
- 退出码为 2，因为结温证据仍不足；这不是整板热签核通过。

## 复现

在已有对应原理图 DRC 的赛事工程上：

```powershell
$env:PYTHONPATH = "src"
python -m lceda_power_review cli doctor
python -m lceda_power_review cli sessions
python -m lceda_power_review cli audit `
  --intent examples/eprj3/power-review-real-board.review.json `
  --project-dir examples/eprj3/power-review-real-board `
  --normalized-output evidence/reproduced-normalized.json `
  --snapshot-output evidence/reproduced-snapshot.json `
  --json
```

离线回归不依赖本机 EDA：

```powershell
python -m unittest discover -s tests -p "test_real_evidence.py" -v
```

它会重放已公开的 CLI 快照，验证修改前失败、修改后通过、热证据仍为 `UNKNOWN`，以及未确认写入在调用 CLI 前被拒绝。

