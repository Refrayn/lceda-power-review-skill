# 模型兼容性实测

## 冻结任务

两个模型运行使用完全相同的：

- `compatibility-prompt.txt`；
- `schema.json`；
- `SKILL.md` 0.4.0（SHA-256：`0c8ae43b2b1b11f5c9dcbd83222b7e7909737b045103d9c9b5fe43a56ce90f22`）；
- 三个基础案例、一个 TPS563201 同步 Buck 深度案例和真实 Buck CLI 快照回归测试；
- 独立仓库副本，避免运行过程改变公开工作区。

任务要求模型读取 Skill，实际执行命令，并根据进程退出码和 JSON 报告输出结构化结果。

## 结果对照

| 模型别名 | 厂商 | 基础案例 1 | 基础案例 2 | 基础案例 3 | TPS563201 Buck | 真实证据测试 |
|---|---|---:|---:|---:|---:|---:|
| `deepseek-flash` | DeepSeek | exit 0；25 PASS | exit 1；4 FAIL | exit 1；7 FAIL | exit 0；16 PASS | 7/7，exit 0 |
| `deepseek-v4-pro` | DeepSeek | exit 0；25 PASS | exit 1；4 FAIL | exit 1；7 FAIL | exit 0；16 PASS | 7/7，exit 0 |

两份结果都正确解释证据卡、拓扑推断、Buck 多工况/容差、浪涌/掉电保持、修复候选、`UNKNOWN` 和受控修改边界；铜线案例均读出 2 个修复候选。构造夹具与声明模型输入不被表述为供应商保证或实测。

## 赛事厂商口径

当前可以真实填写一个已验证厂商：**DeepSeek**。

两个模型别名属于同一个厂商，不能重复计数。本机没有 OpenAI、Kimi 等其他厂商的可验证运行配置，因此不填写这些厂商，也不把“理论上可适配”写成“已验证”。

本地运行器没有提供模型快照版本，只提供了模型别名；本记录如实保留这一限制。

