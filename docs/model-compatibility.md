# 模型兼容性

## 设计边界

规则计算、状态、退出码、证据和 DRC 均由确定性本地程序与嘉立创 EDA CLI 完成。Agent Skill 不依赖特定模型 SDK、厂商私有工具名或模型生成的自由数值。

因此，能读取 `SKILL.md`、调用本地命令并遵守确认边界的 Agent 宿主可以使用同一套规则。模型差异不应改变 `PASS/FAIL/UNKNOWN/NOT_APPLICABLE`、计算值和退出码。

## 已实测厂商

当前公开证据只证明一个厂商：**DeepSeek**。

使用相同冻结提示、Schema、Skill 哈希和独立仓库副本，实际运行了两个模型别名：

| 模型别名 | 基础案例 1 | 基础案例 2 | 基础案例 3 | TPS563201 Buck | 真实证据测试 |
|---|---|---:|---:|---:|---:|
| `deepseek-flash` | exit 0，25 PASS | exit 1，4 FAIL | exit 1，7 FAIL | exit 0，16 PASS | 7/7 通过 |
| `deepseek-v4-pro` | exit 0，25 PASS | exit 1，4 FAIL | exit 1，7 FAIL | exit 0，16 PASS | 7/7 通过 |

两者的规则计数、失败规则集合和退出码与确定性运行一致，并正确说明证据卡、拓扑推断、Buck 深度模型、`UNKNOWN` 与受控修改边界。

本地运行器没有提供模型快照版本，只提供模型别名；这一限制已记录在证据元数据中。两个模型别名属于同一厂商，赛事厂商计数只计一次。

## 未实测厂商

OpenAI、Kimi / Moonshot 及其他厂商当前没有可验证的本机运行记录，不能填写为“已验证”。理论兼容、无厂商 SDK 依赖或其他人的运行结果都不能替代本项目同一版本的真实测试。

## 复现

- 冻结提示：`evidence/model-runs/compatibility-prompt.txt`
- 输出 Schema：`evidence/model-runs/schema.json`
- 结果与元数据：`evidence/model-runs/`
- 本次冻结 SKILL SHA-256：`0c8ae43b2b1b11f5c9dcbd83222b7e7909737b045103d9c9b5fe43a56ce90f22`

测试范围仅证明模型能正确使用 Skill、调用确定性引擎并解释结果。它不证明模型本身给出了正确的电源参数；器件额定值、热阻和设计意图仍必须有可追溯来源。

