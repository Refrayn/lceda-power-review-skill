# 真实 TPS563201 Buck 验证证据

## 工程来源

验证工程由 `lceda-pro 4.1.128` 在赛事期间从零创建。它不是旧 AMS1117 工程改名，也不是外部成品；旧 LDO 验证工程及证据已按用户要求删除。

| 位号 | 真实器件 | 立创编号 |
|---|---|---|
| U1 | TPS563201DDCR | C116592 |
| L1 | MPIT3010-2R2M-LF，2.2 µH | C281241 |
| CIN1 | CC0805X5R25V226MN，22 µF/25 V | C54916823 |
| COUT1 | CC0805X7S10V226MN，22 µF/10 V | C54916829 |
| R1 | RMC060333.2K1%N，33.2 kΩ 1% | C325687 |
| R2 | 0603 ±1% 10K | C2889366 |
| CBOOT1 | CC0603KRX7R9BB104，0.1 µF | C14663 |

原理图和 PCB 均由 EDA API 放置真实系统库器件，手工连线、手工布局布线，未使用自动布局或自动布线。工程包含 46 段物理铜线、12 个真实通孔过孔；关闭并重新打开工程后，官方 PCB DRC 为 0 组违规。

## 证据卡与声明输入

TPS563201 的额定值来自 [TI SLVSD90B Rev. B](https://www.ti.com/lit/ds/symlink/tps563201.pdf) 内置证据卡：

- 输入推荐范围 4.5–17 V，绝对最大 19 V：第 4 页。
- 推荐最高结温 125 °C，RθJA 92.6 °C/W：第 4–5 页。
- VFB 749/768/787 mV，高/低侧 Rds(on) 95/57 mΩ，限流最小 3.3 A，580 kHz：第 6 页。
- 反馈推荐 33.2 kΩ/10 kΩ，输出电感 2.2 µH，输出电容 20–68 µF：第 15 页 Table 7-2。
- 自举电容 0.1 µF：第 16 页。
- 最大推荐占空比 75%：第 19 页。
- 输入/输出电容靠近、SW 短而宽、反馈独立取样和 Kelvin 地等布局条款：第 19 页。

输入/输出电容有效容值、ESR、纹波额定，以及开关损耗、磁芯损耗和 Rds(on) 温度系数是本验证工况的声明模型输入，不被描述为供应商保证值。

## 拓扑自动推断

从真实 JLCEDA 网表自动识别：

- `U1`：TPS563201 Buck。
- `L1`：连接 EDA 自动命名 SW 网络 `$1N8` 与 `3V3`，并从另一端推断输出网络。
- `CIN1`：VIN_5V–GND 输入电容。
- `COUT1`：3V3–GND 输出电容。
- `CBOOT1`：VBST–SW 自举电容。
- `R1/R2`：VOUT–VFB 与 VFB–GND 反馈分压。

匹配中间网络时不依赖用户把 EDA 自动网络 `$1N8/$1N9/$1N12` 手工改名为 SW/VBST/VFB。

## 审查发现与修复

修改前，CIN1 为 10 µF/16 V，声明有效容值 6 µF。`BUCK-CAP-INPUT-001` 发现：

```text
6.0 µF < TI 数据表建议的 10 µF 以上输入去耦
```

报告为 `FAIL`，整板退出码 1，未因其他规则通过而掩盖输入电容问题。

经批准后，通过 EDA API 将 CIN1 替换为 `CC0805X5R25V226MN`（22 µF/25 V，C54916823）。原 0805 焊盘位置和主功率布线保持不变，随后重新导出网表、重新读取 PCB，并重新运行官方 DRC。

进一步的容差包络求解发现：22 µF 器件在 ±20% 容差下若只声明 12 µF 典型有效容值，最坏只有 9.6 µF；同时 0.5 A 最大连续负载配合电感 −20% 后，峰值加 10% 饱和裕量会超过 1.2 A。为此将声明典型有效容值调整为 13 µF，使最坏值为 10.4 µF，并将最大连续输出上限收紧到 0.4 A。

修改后：

- 12 条 Buck 深度规则全部 `PASS`，其中包括多工况与容差包络。
- 汇总为 `PASS=15`、`FAIL=0`、`UNKNOWN=0`、`NOT_APPLICABLE=21`，退出码 0。
- 输入有效容值典型值 13 µF，容差后最坏值 10.4 µF；输入最大电压对 25 V 额定值利用率 0.22。
- 电感峰值与 RMS 由 5.5 V 最坏输入、3.3 V 输出、1.76–2.64 µH 容差范围、580 kHz 和 0.05–0.4 A 负载包络推导。
- 开关节点铜面积约 4.91 mm²，低于声明的 5.5 mm²。
- VFB 物理铜总长约 8.11 mm，低于声明的 9 mm；与 SW 铜保持声明间距。
- 跨层 GND 返回路径连续，最窄铜宽高于声明的 0.3 mm。
- 官方 PCB DRC 仍为 0 违规。

`power-review repairs` 对修改前真实归一化事实能生成增加并联/升级输入电容候选；对铜线与过孔基础案例能生成具体铜宽和并孔候选，但所有候选都保持为计划，只有用户批准且已有受控命令时才写入。

## 复现

```powershell
$env:PYTHONPATH = "src"
& $python -m lceda_power_review cli audit `
  --intent examples/eprj3/power-review-buck-board.review.json `
  --project-dir examples/eprj3/power-review-buck-board `
  --normalized-output evidence/reproduced-buck-normalized.json `
  --snapshot-output evidence/reproduced-buck-snapshot.json `
  --json
```

离线重放：

```powershell
& $python -m unittest discover -s tests -p "test_real_evidence.py" -v
```

`$python` 代表本机 Python 3.11+ 可执行文件。证据文件位于 `evidence/real-project-buck/`，包含修改前后快照、归一化事实、意图和报告。

