# PR-04 需求分析 Agent 开发与验收

基线为 PR #22 的合并提交 `82938cceb9e6abb11e76cf4e92a90b93bce8bd14`。工作分支为 `codex/pr04-requirement-agent`，草稿 PR 目标为 `feature/mvp-multi-agent-workflow`。

## 实现和交接

- `requirement_models.py` 保存用户层需求、来源回合和原文。安装尺寸分当前要求和绝对安装边界。外部工况保存用户给出的固定值、闭区间或单侧限、近似名义值、未知项和多场景标签。记录用户明确指定的专业参数、路线选择权限、自然语言优化偏好及定量门槛。
- `requirement_agent.py` 通过 `make_deepseek_model()` 构造的客户端使用 DeepSeek JSON 模式。LLM 判断意图、上下文指代、语义范围和最值得澄清的缺项。程序按条目校验类型、数值证据、单位、物理取值和权限，保留未获修改授权的原值。冲突尺寸回滚并阻塞交接，独立有效更正仍可保存。合法增量增加需求版本，无实际变化时维持版本。
- 两种模式共用业务逻辑。当安装边界、外部转速和单轴承载荷、自然语言优化方向足够且没有未决冲突时，当前回合就绪。默认每轮最多两个澄清问题。专业参数可由设计阶段决定。保留 `respond(..., clarification_hint=...)` 供未来工作流传入有针对性的澄清提示，提示本身不产生用户权限。
- `requirement_cli.py` 提供独立入口。已有聊天及工作流入口沿用原实现。PR-05 接收就绪的 `RequirementTurn.brief` 及来源；数学目标、内部搜索域、技术路线、计算代表工况和 `DesignTaskBrief` 由 PR-05 构建。
- 环境温度、进油温度、轴承工作温度、位置未指明的温度，以及用户明确指定的固体参考条件各自保留。参考温度建模委托只记录权限。现阶段交接没有新建 `PRESCRIBED_SOLID` 工况，整体稳态热平衡仍待验证。

## 真实模型验收

通过现有客户端连接官方端点 `https://api.deepseek.com`。本轮提供的凭据实际收到 401；使用之前已授权的有效凭据完成验收。默认 `deepseek-flash` 在最小 JSON 探针中返回了可解析结果，无需改变模型配置。探针为 1 次成功调用，47 输入 token、5 输出 token。测试记录采用合成设计需求，本机凭据通过隐藏输入暂存在进程环境。

最终提示版本 `requirement-v6`，**15/15 个场景通过**。其中 P4-01～P4-07 共 8 个运行（P4-06 两种模式各测一次），其余 7 个为扩展自然语言案例。最终运行共 **24 次成功调用，56,580 token**，含 51,258 输入和 5,322 输出。单次 API 耗时中位数为 0.93 秒，最大 1.50 秒。所有已保存的调试和复验矩阵加最小探针累计 134 次成功调用及 292,308 token，含 264,190 输入和 28,118 输出。401 鉴权失败另计。

| 验收编号 | 实际结果 |
|---|---|
| P4-01 | 完整齿轮箱需求一次交接；单轴承载荷及环境、进油温度分别记录。 |
| P4-02 | 模糊电机需求未就绪；询问轴承内圈转速对应关系及安装内径，未从电机名义转速推断工况。 |
| P4-03 | 保留内径定值、外径软上限 100 mm、绝对上限 112 mm、宽度 20～30 mm、转速范围和近似载荷。 |
| P4-04 | 首轮只追问优化方向，补充偏好后就绪，期望寿命保留为非硬限。H03 验证明确的寿命和温度硬门槛分开存储。 |
| P4-05 | 径向载荷修正为 4.5 kN，假设回合不修改状态，授权后当前外径软上限变为 108 mm，绝对上限仍为 112 mm。 |
| P4-06 | 两种模式均一次交接；显式委托材料、润滑、内部几何及参考温度建模。 |
| P4-07 | 外径 48 mm 与内径 50 mm 冲突时保持原需求并阻塞交接；用户撤回冲突条件后恢复就绪。 |
| H01～H07 | 覆盖中文口语与换算、外圈固定及零轴向力、未知载荷多轮补全、来源温度和硬门槛、材料备选、未采纳外径提议、共享单位范围、错误量纲转述，以及分别委托的保持架与油品。 |

最终 [真实对话记录](pr04/live_dialogues.md) 与 [P4-05 交接 JSON](pr04/requirement_brief.json) 随 PR 提交。原始模型响应、逐回合解析、调用耗时和 token 统计保存在本机 `D:/RotorStudio/bearing_mvp_acceptance/pr04_requirement/acceptance_v6.json`。同一目录保留历史失败矩阵及 H03 的交接 JSON。

| 调试与复验 | 暴露的问题和处理 |
|---|---|
| `core_initial.json` 0/8；`core_v2.json` 3/8 | 应用文本出现在数值键、问题返回对象、模型提前换算单位；加入单条编辑校验、兼容问题文本以及等量换算证据校验。 |
| `core_v3.json` 7/8；`core_final.json` 7/8；`holdout_final.json` 4/4 | 旧值被保护时仍可能漏报新增几何冲突；分开检查矛盾和授权。材料委托曾在一轮漏提取，保留失败。 |
| `acceptance.json` 11/14 | 模型逐部件表达的材料委托与整组委托等效，验收改为检查权限实际范围。共享单位的宽度范围暴露中英文单位别名不统一，修复并加入回归。 |
| `acceptance_final.json` 13/15 | 模型把撤回冲突写成编辑，并同时提交重复澄清；增加有限的协议兼容。外圈明确静止但模型漏给引用时，程序可用本轮直接证据校验，也验证了否定句不被当成静止。 |
| `acceptance_v6.json` 15/15 | 修正后完整复跑。较早的留出用例曾参与故障定位，后续复跑视为回归证据。新增自然语言案例保留初测记录。 |

## 离线回归

Windows 本地执行全量离线测试，**482 passed，5 deselected**。跳过的是已有标记为 `live` 的测试；本 PR 的在线验收单独执行。Ruff、独立 CLI 帮助及暂存差异检查通过。17 条警告来自现有 LangSmith 依赖的 Python 弃用项。

```powershell
Set-Location 'D:/RotorStudio/bearing_agent_system'
$env:ROBAS_DGB_REFERENCE_DATA = 'D:/RotorStudio/robas_dgb_validation/runs/agent_only_acceptance/final/reference43.txt'
.\.venv\Scripts\python.exe -m pytest -q -m 'not live'
.\.venv\Scripts\python.exe -m ruff check .
git diff --cached --check
```

新增 11 个离线测试结果，覆盖同轮就绪与原始温度、不同模式、换算及无证据数字拦截、权限与绝对边界、安装矛盾及撤回、外部澄清提示、原始多工况、空白模型结果和部分有效更新。

## 自审与已知边界

新增生产模块限于数据、会话与薄 CLI。复用 PR-02 的 `Authority`、类型和单位换算以及现有模型配置。进程内保存当前需求书与有限对话上下文，落盘是就绪交接书的导出。没有新的数据库、模型客户端、优化器或工作流。

响应验证能够拦截无来源数字、错误量纲、未经更正的原值覆盖、不可用的闭区间和已识别的装配矛盾。中文否定、指代、载荷归属与授权语义仍部分依赖模型理解；同一回合出现多个相同数值时，仅凭数字无法证明归属。严格不等式或关键语义冲突需要模型识别后提出澄清，交接书使用闭区间。复杂中文口语数字、单位省略和跨较长对话的指代仍可能需要澄清。少量真实样例能检验实际行为，泛化程度仍需独立复核。API 失败时，本轮保留此前数据，并提示重试。

## 本机交互

```powershell
Set-Location 'D:/RotorStudio/bearing_agent_system'
.\.venv\Scripts\python.exe -m bearing_agent_system.requirement_cli --mode collaborative --out 'D:/RotorStudio/bearing_mvp_acceptance/pr04_requirement/manual.json'
```

未配置 `DEEPSEEK_API_KEY` 时，CLI 会提示隐藏输入。可通过 `DEEPSEEK_MODEL` 或 `--model` 切换模型，弱交互模式用 `--mode autonomous`。输入 `/brief` 查看当前需求，`/status` 查看缺项，`/new` 新建本次进程内会话，`/exit` 退出。输出文件保留最近一次就绪的需求书。

如需独立复跑在线矩阵，请先给当前进程配置有效凭据，再执行以下命令。

```powershell
$env:RUN_DEEPSEEK_LIVE = '1'
$env:DEEPSEEK_BASE_URL = 'https://api.deepseek.com'
.\.venv\Scripts\python.exe -m examples.pr04_requirement_live --group all --out 'D:/RotorStudio/bearing_mvp_acceptance/pr04_requirement/acceptance_recheck.json'
```
