# Remotion 项目介绍视频 Brief

## 使用时机

这份 brief 供后续专门 subagent 制作视频使用。该 subagent 必须先加载并遵循：

- `remotion:remotion-best-practices`
- `remotion:remotion-create`
- 如加入旁白字幕，再加载 `remotion:remotion-captions`

制作根目录遵守个人规则：

- 项目：`D:\Remotion\effects\lceda-power-review-intro\`
- 共用素材与导出：`D:\Remotion\assets\`、`D:\Remotion\out\`
- 建议成片名：`D:\Remotion\out\lceda-power-review-intro.mp4`

## 成片定位

- 面向赛事评委、硬件开发者和开源社区。
- 目标时长 70–90 秒，1920×1080，30 fps，中文旁白与可读字幕。
- 画面重点讲清“规则如何审查、失败时怎样解释、证据为何可信”，少用空泛口号。
- 必须使用当前仓库可复核的真实命令、真实输出和真实测试数字；禁止伪造 GUI、模型实测、真实 PCB 项目、EDA 写入或打样结果。
- 当前基础版尚未接入真实嘉立创 EDA CLI 和 `.eprj3`。若在完成该阶段前录制，成片必须明确标注为“基础版里程碑演示”，不能当作最终完赛演示。最终提交版应在真实 CLI 集成完成后重新录制对应片段。

## 必须保留的参赛信息

- 视频标题、简介或发布信息中必须原样包含：`#嘉立创EDA AI生态热身赛`
- 建议同时在片尾展示同一话题，方便核对。
- 仓库链接：`https://github.com/Refrayn/lceda-power-review-skill`
- 项目名：`LCEDA Power Review Skill`

## 推荐分镜

### 0–6 秒：问题钩子

画面：ERC/DRC 绿色通过标记与一组电源风险卡片并置。

旁白方向：“DRC 没有报错，不代表稳压器不会过热、走线压降不会越界。”

事实要求：说明 DRC 与电源规则检查的职责差异，不暗示项目已经替代 DRC。

### 6–18 秒：工程痛点

画面依次出现：

- TPS563201 Buck 的反馈最坏容差、损耗和自热结温；
- 电感峰值/有效值电流；
- 走线压降和过孔组载流；
- 未知参数不能默认为通过。

不要展示未经项目运行的假数据或仿造的 EDA 界面。

### 18–32 秒：核心工作流

用清晰流程图表现：

```text
设计意图 -> 规则编译 -> 工程事实
         -> 确定性判定 -> PASS / FAIL / UNKNOWN / NOT_APPLICABLE
         -> 修改建议 -> 用户批准后执行 -> 重新计算与完整复验
```

说明模型只负责需求理解、追问、解释和修改规划；规则计算与放行由确定性引擎完成。

### 32–55 秒：三个真实案例演示

画面必须来自仓库实际命令或由真实终端输出排版，不要手写与程序不一致的结果。

1. 正常 5V→3.3V 案例：显示通过计数和退出码。
2. TPS563201 Buck 深度案例：显示证据卡来源、纹波/损耗/结温与布局约束。
3. 铜/过孔案例：显示压降、载流、线宽、间距、焊环、板边失败。

建议先录取：

```powershell
$env:PYTHONPATH = "src"
python -m lceda_power_review audit examples/cases/case1_normal_5v_to_3v3.json
python -m lceda_power_review audit examples/advanced_buck/tps563201_5v_to_3p3.json
python -m lceda_power_review audit examples/cases/case3_copper_via_underrated.json
```

当前 0.4.0 的真实回归数字是 57 项测试通过。最终版如测试数量或输出变化，必须重新运行并更新旁白，不能沿用旧数字。

### 55–68 秒：七个基础方向

用紧凑图标矩阵展示已实现的基础层：

`PowerRule`、`USBGuard`、`BootPin`、`LayoutPolicy`、`FabPolicy`、`RuleCompiler`、`BlockReuse`。

字幕强调它们目前运行在规范化事实 JSON 上；真实 `.eprj3`/CLI 适配属于后续里程碑。

### 68–80 秒：可信输出与边界

展示一条真实 JSON 证据或报告片段，突出：

- 规则编号、输入、公式和余量；
- `UNKNOWN` 不等于通过；
- 构造夹具不替代数据手册或真实工程。

如果最终版本已经完成真实 `.eprj3` 和 CLI 修改闭环，则此处改为展示实际工程哈希、修改前后值、完整 DRC 和复验结果，并删除“尚未接入”的旧限制说明。

### 80–90 秒：收尾

画面：

- 项目名与 GitHub 地址；
- `#嘉立创EDA AI生态热身赛`；
- 一句准确的项目定位：“面向嘉立创 EDA CLI 的规则驱动电源设计审查助手”。

## 视觉与制作要求

- 风格采用工程仪表盘、规则卡片、铜线几何与计算证据，避免夸张“万能 AI”视觉。
- 中文字体清晰，代码和数字保持足够字号；终端内容分屏放大关键行。
- 颜色固定表达状态：通过、失败、未知、不适用均带文字，不能只靠颜色区分。
- 旁白读法准确：`PASS`、`FAIL`、`UNKNOWN` 可使用中文解释，但屏幕保留原术语。
- 不展示本机用户名、API Key、私人路径或不必要的桌面内容。
- 成片导出后必须用 `ffprobe` 核对编码、分辨率、帧率、时长与音轨；抽取首中尾和关键转场帧逐张检查，确认文字未裁切、无黑帧、与仓库事实一致。
- 发布前同时核对视频标题/简介和 README 都保留完整统一参赛话题。

