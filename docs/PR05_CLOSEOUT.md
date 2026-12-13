# PR-05 合并前整改验收

相对于独立审查基线 `04f5ced`，本轮复用原有两个模型决策、设计问题编译、条件粗采样和统一物理评价。[PR #24](https://github.com/GB412/bearing_agent_system/pull/24) 的目标分支为 `feature/mvp-multi-agent-workflow`。

## 最终收尾

- PR-03 发生重复提议、几何提议失败或零评价时，仍可把该优化阶段交给 PR-05。同进程阶段携带任务签名、路线 ID、实际配置和求解设置，核验后提供提议数、拒绝分布、停止原因和进展。缺少来源的空阶段无法用于重规划。
- 候选证据须通过现有的 `CandidateVerificationResult.run_settings` 一致性检查。序列化报告可用于查阅。失去同进程来源的评价需按当前设置重新评价，符合条件时可命中原物理缓存。
- `configuration_basis` 同时接受文本及含 `reason`、可选 `research_assumption` 的说明对象。嵌套 `value` 属于说明元数据，实际设定以路线字段、用户限制和既有默认配置为准。回放 G02 保存的真实 PR-04 和 PR-05 响应后，三条路线均通过编译和合法域构建。此回放未发起新的 API 或 RoBAS 计算，保留了下方的历史失败与实际计算记录。

本轮 Windows 全量离线回归为 **537 通过，5 项既有在线用例未选中**。Ruff 和 Git diff 检查通过。

PR-07 管理完整路线历史与优化状态。有效路线配置变化后，须从新的 `RouteOptimizationProblem` 建立对应的优化状态；旧配置的评价留作历史，不导入新状态。底层物理缓存仍由有效求解输入及既有配置规则校验。

## 修改和接口

| 文件 | 整改内容 |
|---|---|
| `bearing_design_agent.py` | `design(previous=…, feedback=…)` 接收 PR-03 的 `OptimizationStage`、通用 `StageEvaluationSummary` 和单点 `CandidateVerificationResult`。先检查任务签名、路线 ID、从实际路线配置与候选参数重算的身份、评价身份和合法几何。重新汇总阶段候选，并向模型提供阶段进展、违约统计和至多六条含工况及物理引用的候选证据。没有候选的单独阶段无法核对身份。 |
| `bearing_design_agent.py` | 允许修订模型更新路线配置或优先盒。重建时检查原任务权限，逐条保留有效备选。相同任务、有效配置、搜索盒、采样控制和求解设置复用同进程粗筛记录。修订反馈或方案解析失败时，已验证且与当前执行设置相符的路线仍可作为备选，同时输出阻塞原因。 |
| `bearing_design_task.py` | 整组限选材料按部件适用性缩减合法子集，再与部件专项选择取交集。区分未知、已知但不可用及过滤后无合法材料。常规钢、陶瓷和高温钢是目录类别，每类由模型从合法记录中选择。GCr15 的名义物性代理有独立标记。 |
| `bearing_design_task.py` | 每项优化偏好须有数学目标、硬门槛引用、定性依据或不可量化声明。数学目标保存原偏好和转换依据，校验受支持指标、索引、工况及聚合。方向和自然语言对应由模型解释。硬门槛继续逐项编译。 |
| `bearing_design_task.py`、`requirement_models.py`、`requirement_agent.py` | 第一轮读取现有工程范围、材料部件关系、物理指标和生效的初始游隙研究窗口。当前默认 0～5 μm，用户明确的合法范围优先。保留原始固定工况数值，允许模型复述时发生极小舍入误差。需求侧利用现有选择事实捕获配合和装配参考温度，并分别记录独立偏好及获授权材料清单。明确的固定数值有来源才编译，无法可靠映射的公差代号或范围会阻塞并报告。非默认支承材料、配合和装配参考温度须有研究依据。 |
| `tests/test_pr05_bearing_design.py`、`examples/pr05_design_acceptance.py`、`examples/pr05_generalization_acceptance.py` | 新增材料权限、偏好覆盖、浮点、配合、真实引擎阶段的新候选、跨任务及跨路线配置反例、同设置粗筛复用和路线保留检查。扩充真实回归和固定留出验证入口。 |

## 真实 DeepSeek 与 Windows RoBAS

使用真实 `deepseek-flash` 和 Windows `RoBAS_v2.exe`。按 DATA 请求落盘与进程日志核对真实启动次数，缓存请求单独记录。

| 类型 | 真实模型调用 / token | EXE 启动 / 缓存命中 | 结果 |
|---|---:|---:|---|
| 原案例首轮，v4 | 2 / 20,517 | 0 / 0 | 模型返回额外的偏好处理类型或无原始偏好索引的目标，结构验证拒绝，保留失败。 |
| 原案例复验，v5 | 6 / 98,839 | 49 / 10 | P5-01～P5-07 共 10 项断言全部通过。两个引擎新候选进入阶段，使用阶段证据修改主攻路线的搜索推荐，原有两条陶瓷备选保留。实际压辊研究门槛淘汰了样本。 |
| 留出首测，v4 | 6 / 33,351 | 19 / 0 | 离心机与托盘辊均完成真实求解、两目标编译和引擎交接。两组需求均合写两个独立偏好。离心机材料限定集合被记成开放委托，未通过权限断言。 |
| 同一输入修正后复验，v5 | 5 / 32,125 | 14 / 0 | 离心机全部通过。托盘辊的偏好已分开，提案把配合依据填成对象，违反要求的文本结构。编译安全停止，本轮没有该案例的实算。该结果未继续调参重试。 |
| 最终代码回放 | 0 / 0 | 0 / 59 | 回放六条原案例真实响应，任务路线、粗筛候选 ID、推荐和阶段反馈交接与实算复验一致。原有物理缓存命中 59 次。 |

[固定留出输入、验收标准、种子与额度](pr05/holdout_cases.json) 在首次调用前封存，SHA-256 为 `0f0509c54253431be5de09a21c03e7c7a1143b10110e0537c4bc32d949f98105`。两组案例均由真实 Requirement Agent 输出 `RequirementBrief`，现场环境与进油温度独立保留，给定固体参考按假设记录。复验属于回归。宏观整体稳态温度继续未验证。

[机器验收回执](pr05/closeout_acceptance.json)和[原始模型响应与用量](pr05/closeout_model_decisions.json)随 PR 提交。Windows 原始资料放在 `D:/RotorStudio/bearing_mvp_acceptance/pr05_design/review2/pr05_closeout_evidence.zip`。含真实请求上下文、PR-04 输出、编译任务、引擎阶段、失败原文以及 DATA、OUT、进程日志、输入清单和解析结果。归档的 1,193 个证据文件通过逐项 SHA-256 和 ZIP 完整性验证，归档 SHA-256 为 `785a019ecb1b32159920379a3266235c201373239769f70fec3136fac2a5ebf9`。

## 软件回归和自审

`python -m pytest -q -m 'not live'` 为 526 通过，5 项既有在线用例未选中。另执行 `python -m ruff check .` 和 `git diff --check`，均通过。实算入口如下，按[原验收](PR05_DESIGN_ACCEPTANCE.md#本机复现)配置本机资源和 DeepSeek 凭据，每次指定新的输出目录。

```powershell
$env:RUN_DEEPSEEK_LIVE = '1'
.\.venv\Scripts\python.exe -m examples.pr05_design_acceptance --group all --resources $resources --reference-data $reference --out $regressionOut
.\.venv\Scripts\python.exe -m examples.pr05_generalization_acceptance --resources $resources --reference-data $reference --out $holdoutOut
```

阶段反馈直接使用已有工程类型，粗筛保存已有的评价结果，路线筛选调用原优化引擎的条件提案。证据可用于调整候选路线或优先盒，原始授权始终由现有合法域保护。研究筛选样本有限，少量失败样本、模型内达标、目录名义物性或未知收敛状态各有证据边界。目录油品只进入已启用的保持架黏度界面和 κ 筛查，固定滚道油模型维持原口径。跨进程重载不能证明同进程粗筛设置一致时，现有物理缓存仍可参与重新评价。路线历史和调度留给后续总控。
