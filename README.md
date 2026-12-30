# LCEDA Power Review Skill

> 参赛话题：**#嘉立创EDA AI生态热身赛**
>
> 参赛赛道：**AI Agent 赛道**
>
> 项目形态：面向嘉立创 EDA 专业版 CLI 的电源设计审查 Agent Skill

本项目提供一个以确定性规则为核心的电源设计审查助手。它通过嘉立创 EDA 专业版 CLI 读取设计意图和真实 `.eprj3` 工程，在原理图与 PCB 两个阶段检查电源路径、器件余量、功耗温升、压降载流、保护、去耦和回流，并给出有证据、可执行的改版计划。

只有用户明确批准后，助手才通过嘉立创 EDA CLI 应用范围内的局部修改，并在修改后重新计算和运行完整检查。

## 当前状态

当前 0.4.0 版本已经包含：

- 以 `lceda-pro` 为唯一通道的真实 CLI 适配器。
- 可直接安装和读取的 Agent Skill：`skills/lceda-power-review/SKILL.md`。
- 从真实 `.eprj3` 提取工程信息、JLCEDA 网表、BOM、器件、焊盘、铜线、过孔和官方 PCB DRC。
- 电源、USB、MCU 启动脚、布局、制造、规则编译和模块复用基础规则。
- 经明确确认后修改指定网络走线宽度、重新读取、规则复算和完整 DRC。
- 从真实网表推断 Buck 的输入/输出/自举电容、电感、反馈上下电阻和功率网络。
- 页级可追溯器件证据卡，以及同步 Buck 的最坏工况、反馈容差、纹波、器件应力、损耗、效率、自结温和自热迭代。
- 输入/输出电容有效容值、纹波电流、ESR、电压降额和温升模型。
- 热环路距离、SW 铜面积、VFB 长度/间距和返回路径瓶颈几何验证。
- 多工况与容差包络求解，以及软启动浪涌能量、电容掉电保持时间、自动修复候选枚举。
- 赛事期间从零创建的真实 TPS563201 同步 Buck 验证板；审查发现单颗 10 µF/16 V 输入电容有效容值不足，替换为 22 µF/25 V 后，最坏工况进一步把连续输出上限定为 0.4 A、有效容值典型值定为 13 µF，最终 15 PASS、0 FAIL、0 UNKNOWN，官方 PCB DRC 保持 0 违规。

证据卡、电容 ESR/有效容值或其他模型参数缺失时仍输出 `UNKNOWN`，不会把未完成的分析写成通过。项目视频尚未制作。

本项目从赛事期间的新仓库开始建立，不迁入赛前已有项目的源码或成品。

## 基础功能

| 方向 | 当前已实现 |
|---|---|
| PowerRule | LDO 额定电流、最坏压差和结温；电感峰值/有效值电流；功率器件显式降额；走线压降；过孔组载流 |
| USBGuard | Type-C sink CC 下拉、VBUS 范围、差分线长度差、ESD 布局距离、Hub 总电流与过流限值 |
| BootPin | GPIO 重复分配、保留脚冲突、必需功能映射和启动配置脚偏置 |
| LayoutPolicy | 关键对象最大距离、顺序布局路径和布局禁布区 |
| FabPolicy | 最小线宽、同层不同网络间距、过孔焊环和器件/过孔板边净距 |
| RuleCompiler | 把受限中英文电源/硬件约束编译为带单位、算子、阈值和所需证据的结构化规则 |
| BlockReuse | 模块定义验证、类型化参数替换、范围校验、约束编译及实例化后重新验证标记 |
| 深度电源 v0.3 | 同步 Buck 工作范围、反馈容差、电感纹波/峰值/RMS、输入/输出电容、导通/开关/磁芯/ESR 损耗、结温自热、限流、热环路、SW 铜面积、反馈布局和返回路径瓶颈；保护器件协调 |
| 轻量深化 v0.4 | 输入/负载/温度/器件容差组合包络、启动平均电流与 I²t、掉电容值/保持时间，以及 E96 反馈、并联电容、铜宽、并孔和储能修复候选枚举 |

统一结果状态为 `PASS`、`FAIL`、`UNKNOWN`、`NOT_APPLICABLE`。退出码约定为：`0` 表示没有失败或未知项，`1` 表示存在失败项，`2` 表示存在证据不足项，`3` 表示输入或使用错误。

## 运行基础版本

无需第三方运行依赖，Python 3.11 以上即可：

```powershell
$env:PYTHONPATH = "src"
python -m unittest discover -s tests -v
python -m lceda_power_review audit examples/cases/case1_normal_5v_to_3v3.json
python -m lceda_power_review audit examples/cases/case2_ams1117_overload.json --json
python -m lceda_power_review audit examples/advanced_buck/tps563201_5v_to_3p3.json --json
python -m lceda_power_review compile "USB D+ 与 D- 长度差不超过 3 mm" --json
python -m lceda_power_review blocks instantiate examples/blocks/usb_protected_ldo_5v_to_3v3.json --params-json '{"load_current_a":0.25}'
python -m lceda_power_review repairs examples/cases/case3_copper_via_underrated.json --json
```

当前测试套件包含 **57 个自动化测试**，覆盖三组基础案例、TPS563201 Buck 深度模型、多工况/容差、浪涌与掉电保持、修复候选、器件证据卡、拓扑自动推断、真实 Buck CLI 网表和 PCB 证据、写入确认保护、编译器、规则和模块实例化。

真实工程读取与受控写回命令：

```powershell
python -m lceda_power_review cli doctor
python -m lceda_power_review cli sessions
python -m lceda_power_review cli audit `
  --intent examples/eprj3/power-review-buck-board.review.json `
  --project-dir examples/eprj3/power-review-buck-board `
  --json
```

真实工程修改结果、哈希和剩余限制见 [真实工程验证证据](docs/real-project-evidence.md)。

## 已确定的范围

- 覆盖低压直流电源设计，包括低压电源链和开关电源的工程审查。
- 首版主要面向 24 V 以下、单路 5 A 以下的板级直流电源。
- 同时审查原理图和 PCB，并分别设置门禁。
- 规则判断、数值计算和验收由确定性程序完成。
- 模型负责理解需求、发现缺失信息、追问、解释证据和规划受控修改。
- 关键修改先形成方案；用户确认后由 CLI 应用，再重新计算和验证。
- 首版交付至少三个可运行案例和一份赛事期间新建的真实 `.eprj3` 工程验证记录。

市电输入、AC-DC 隔离、安规认证、完整 EMI 认证和缺少可信模型的环路稳定性签核不属于首版自动判定范围。证据不足时，结果必须保持 `UNKNOWN`。

## 核心原则

1. **事实来自工程和明确输入。** 不从网络名称或经验直接编造额定值。
2. **规则可以追踪。** 每条结论都记录规则编号、输入证据、计算过程、结果和适用范围。
3. **未知不等于通过。** 规则结果区分 `PASS`、`FAIL`、`UNKNOWN` 和 `NOT_APPLICABLE`。
4. **修改必须受控。** 写入前保留快照和变更计划，只执行用户批准的局部修改。
5. **复验独立于修改。** 应用修改后重新读取工程，重新计算、运行完整 DRC，并报告修改前后的差异。
6. **CLI 是唯一执行通道。** 连接、读取、修改和验证均通过嘉立创 EDA 专业版 CLI；无法连接或能力不足时停止相关操作。

## 工作流

```text
用户需求
  -> 结构化设计意图与未知项
  -> 通过 EDA CLI 提取原理图、BOM、PCB 与几何事实
  -> 编译并执行规则
  -> 原理图门禁
  -> 布局布线建议或受控修改计划
  -> 用户批准
  -> CLI 局部修改
  -> PCB 规则复算、完整 DRC 与差异核验
  -> 中文审查报告和机器可读证据
```

## 三个核心验收案例

1. 正常的 5 V 转 3.3 V 小负载电源板：规则通过，或仅保留有依据的待确认项。
2. AMS1117 压差、负载和散热边界越限：计算功耗与温升，阻止直接放行，并提出更换拓扑或降低前级电压等受控方案。
3. 电源走线或过孔载流不足：识别压降或温升越限，应用一项经用户批准的局部修改，重新计算并通过完整 DRC。

详细判定标准见 [验收条件](docs/acceptance-criteria.md)。

## 文档

- [项目章程](docs/project-charter.md)
- [系统架构](docs/architecture.md)
- [规则模型](docs/rule-model.md)
- [基础功能与事实格式](docs/basic-features.md)
- [真实工程验证证据](docs/real-project-evidence.md)
- [模型兼容性边界](docs/model-compatibility.md)
- [Remotion 视频制作简报](docs/video-brief.md)
- [参赛提交状态](docs/submission-checklist.md)
- [立项目标完成情况简述](docs/submission-summary.md)
- [验收条件](docs/acceptance-criteria.md)
- [实施路线](docs/roadmap.md)

## 许可证

本项目使用 [MIT License](LICENSE)。

