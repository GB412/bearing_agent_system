# PR-03 基准数值优化引擎验收

开发基线是 PR #21 合并提交 `da85c30`。代码位于 `codex/pr03-optimization-engine`。引擎服务第三章工程实验，使用人工结构化任务和原版 Windows RoBAS。

## 接口与范围

`OptimizationEngine` 提供 `start(problem, seed, coarse_results=...)` 和 `run_stage(problem, state, limits)`。调用方持有同进程状态及一个固定种子的随机数生成器。搜索历史记录有效几何键、统一评价对象和原始运行目录。阶段反馈复用 PR-02 的 `StageEvaluationSummary`，补充提议数、合法评价数、累计次数、全局分资格 Pareto、目标边际最值及失败证据。跨进程快照与异常中断恢复列为暂缓事项，示例生成的 JSON 是验收报告。

条件提案按实际精度选 d、D、B，然后合用沟道的径向必要条件和兜孔宽度提议球径、节圆、球数和曲率。最后调用原 `checked_geometry()`。固定参数、来源精度格点、离散选项和整数 Z 都沿用既有边界。首阶段优先在推荐空间提议，连续约半个阶段的提议都未得到新点时，剩余提议额度转入合法域。后续阶段交替做合法域全局提议与邻域扰动。

无可交付锚点时，低违约排序用作基准引擎的启发式选点，并保留全局提议。归一化以非零阈值的绝对值为尺度，零阈值、未验证值和计算无效项没有评分。分数的适用范围限于已观测的超限，短路跳过的工况保持未验证。

候选去重依据有效几何、DATA 游隙和实际路线配置，保留原候选 ID 和任务独立的评价 ID。粗筛结果须来自同一任务、实际路线和同一进程中的相同 `PhysicalRunSettings`，求解设置只作为运行时来源保存。任务、路线或求解设置变化时须重建状态。历史 JSON 可以作为报告查看，历史候选重新经过统一评价后能按已校验的 DATA 和 EXE 键命中原缓存。既有求解和缓存代码沿用 PR-02。

## 真实计算结果

固定 seed 308，M50 研究路线，两项已声明工况。目标为最小环形包络体积和最不利工况最小功耗。整体稳态温度仍待验证，因此得到的是条件化前沿。先用真实粗采样评估 3 个候选（6 次 EXE），导入后在同一进程连续执行下列阶段。

| 阶段 | 提议 | 新评价 | EXE 启动 | 缓存命中 | 资格和进展 |
|---|---:|---:|---:|---:|---|
| 1 | 5 | 5 | 10 | 0 | 全在推荐域，5 个条件化，功耗边际最值更新为 51.36 W |
| 2 | 5 | 5 | 7 | 0 | 3 次全局、2 次邻域评价，2 个条件化、3 个研究门槛超限，目标边际最值未改善 |
| 暖缓存复跑 1–2 | 10 | 10 | 0 | 17 | 按相同顺序产生相同的候选、目标及前沿，阶段状态独立重建 |

边际最值分别取前沿每个目标的极值，可以来自不同候选。阶段改善按各资格组中新增的非支配目标向量判定。即使边际最值不变，新的 Pareto 折中仍记为改善。相同资格内的重复向量不增加改善次数。

### P3-01～P3-06 证据

| 编号 | 结果 |
|---|---|
| P3-01 | 原版 EXE 完成真实多工况阶段搜索。在独立外径对照中，第一阶段只能提议 D=110 mm，续跑评到推荐域外的 D=107.29 mm。环形包络体积由 203349 降至 190876 mm³。较小点的两工况原始计算已在真实粗筛/搜索实验中产生，本次对照命中同一物理缓存。 |
| P3-02 | 同一 seed、同样的阶段上限及导入顺序复跑，候选 ID、资格、目标、提议统计和全局前沿一致。Windows 冷暖缓存的 EXE 和命中计数分别记录。 |
| P3-03 | 粗筛导入的 3 个点未再次送评。阶段 2 从阶段 1 的状态继续。外径对照阶段 3 达到 24 次提议上限，全部为重复有效点，新增评价及 EXE 均为零。新增首阶段回退对照在推荐域先得到一个点，随后 12 次提议重复，第 14 次提议在合法域得到新点。 |
| P3-04 | 把 Current LP 基本寿命的研究下限设为 10000 h，首阶段无可交付点。第二阶段仍沿已知违约候选的邻域评价新几何，两个阶段各短路后续工况。独立异常对照明确设置初始游隙 80 μm，两阶段各评价一个候选，共四个工况真实退出 408，均归为 `CALCULATION_INVALID`，原始日志和部分 OUT 保留。 |
| P3-05 | 新寿命门槛任务拒绝接续旧状态。以新状态对同一几何重评，评价 ID 改变，两次命中底层物理缓存，旧前沿不进入新任务。离线用例另外验证同名路线换材料、求解设置不同及求解设置来源未知的粗筛导入拒绝。已有状态也拒绝以不同求解设置续跑。 |
| P3-06 | 固定候选序列的测试引擎用同一调用程序完成两阶段，给出同一结构和可核对的全局前沿。正式基准仍用真实 EXE。 |

收尾复验共 **29 次真实 EXE 启动、25 次缓存命中**。29 次包含 25 个退出 0 和 4 个退出 408。相对首轮验收，新增的 4 次缓存命中全部来自首阶段回退对照。原有案例的固定种子候选顺序、阶段提议计数、资格、目标和前沿一致。成功输出仍按各工况记录 `convergence_status` 及工程状态。任务的数值改善限于声明的模型与所评工况。

## 回归、自审与复现

- Windows 本地离线全量 471 项通过，5 项真实 LLM 测试未选中。Ruff 与 Git diff 检查通过。收尾测试覆盖新增折中点、重复与被支配向量、同进程求解设置隔离，以及推荐域得到首个点后的回退。
- 初版已复跑 PR-02 真实验收，三条材料路线的 DATA 和 OUT 哈希与原验收一致，旧基准及两次真实 408 都通过。回执位于 `D:/RotorStudio/bearing_mvp_acceptance/pr03_pr02_regression/acceptance.json`。
- 生产新增一个引擎模块。与 PR-02 共用候选身份、评价、缓存和 Pareto 规则。逐阶段上限由调用方传入，选点只用固定策略和一次随机数流。阶段报告的零改善、无可交付、已知研究违约和 408 分别表达。

取原版 Windows 资源和原参考 DATA，在项目根目录复跑。

```powershell
$root = 'D:/RotorStudio'
$resources = Join-Path $root 'ui_rotorstudio-9857bcc7afce658be15dfd2b559a55cb12b55bbd/NetLib/RoBAS_Resources'
$reference = Join-Path $root 'robas_dgb_validation/runs/agent_only_acceptance/final/reference43.txt'
$out = Join-Path $root ('bearing_mvp_acceptance/pr03_replay_' + [guid]::NewGuid().ToString('N'))
.\.venv\Scripts\python.exe -B -m examples.pr03_engineering_acceptance `
  --resources $resources --reference-data $reference --out $out
$env:ROBAS_DGB_REFERENCE_DATA = $reference
.\.venv\Scripts\python.exe -m pytest -q -m 'not live'
.\.venv\Scripts\python.exe -m ruff check .
git diff --check
```

[机器可读验收回执](pr03/optimization_acceptance.json)含阶段计数、参考 DATA 和 EXE 哈希。收尾复验位于 `D:/RotorStudio/bearing_mvp_acceptance/pr03_review_v1`，其中 `initial-fallback.json` 记录首阶段回退。阶段 JSON 引用 `runs/run-*` 的原始 DATA、OUT、进程日志、求解回执和解析结果。首轮归档仍保存在 `D:/RotorStudio/bearing_mvp_acceptance/pr03_acceptance_v1`，其中 `representative_evidence.zip` 的 SHA-256 为 `b2efeaed7ad543e3194c02e4d50703e83b19c01b0e9593ae05b2fb79c8450d92`。
