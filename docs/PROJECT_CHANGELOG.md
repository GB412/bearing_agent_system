# 项目长期变更记录

本文件从2026-11-25本次修改开始追加记录；不补写或推测此前未留存记录。

## 2026-11-25 保持架类型退出用户层

| 日期 | PR/Commit | 修改模块 | 修改原因 | 实际变化 | 测试结果 | 项目影响 |
|---|---|---|---|---|---|---|
| 2026-11-25 | GitHub PR #7；未提交；业务基线 `2ebc001ef9a42ad1926bef26cc58497f0c6fc39a` | 用户模型、字段目录、提示词、回复标签、合同回归与架构/进度文档 | 用户明确要求删除保持架类型，保持旧会话不兼容，并同步架构 | 必需项由15减为14；保持架材料保留；删除字段不能写入或进入推荐；五优化槽、材料润滑、约束目标保留 | 完整离线pytest：197 passed，5 deselected（24.87s）；Ruff通过；真实模型与RoBAS未运行 | 计算层承担保持架构型、游隙/配合配置；当前草案不等于计算就绪；未开始后续PR |

分支：`feature/pr03-engineering-knowledge`。以上为本次未提交修改，不伪造新提交号。

文件/模块：`src/bearing_agent_system/{models,parameter_catalog,agent_prompt,reply_guard}.py`；`tests/{test_designbrief_v2_contract,test_pr02_conversation,test_pr03_recommendation_adoption}.py`；README、MASTER_PLAN、v2字段合同、架构与验收矩阵、PROJECT_MANUAL/PROJECT_CHANGELOG。新增测试验证保持架类型结构拒绝、set/replace/propose拒绝、保持架材料仍可保存及必需项为14。

验证环境：本机 `bearing-agent` Conda环境；pytest使用独立临时目录和离线模式。离线结果只说明相应确定性合同和回归通过，不代替真实LLM、多轮体验或工程验收。

## 2026-11-26 · GitHub PR #11，RoBAS 8.11 保持架界面黏度映射

日期 | PR/Commit | 修改模块 | 修改原因 | 实际变化 | 测试结果 | 项目影响
---|---|---|---|---|---|---
2026-11-26 | #11 / 316d425a70bb2c53a78ce603ef83e8fb93146a49 | RoBAS DGB 输入构造与回归 | 原分支查库后继续将两处保持架黏度固定为模板值 | 根据两个独立 option=2 写入工作温度动力黏度，manifest 标明界面 | Windows 真实求解、C# 物性对照、专测 20 通过、全量离线 265 通过（5 项 live 未运行）、Ruff 通过 | 不改变草案合同。下游仅可将已列出的界面识别为已映射
2026-11-26 | Bearing_CAD #99 / ed67cbee78ce8d43aead50ae5a644ea25ace233a | probe 与 OUT 解析 | 核实 39 行与结果数据来源 | 本仓库未更改该项目 | 指定测试 64 通过（含本机历史算例），原版基准 OUT 字节一致 | 收敛仍 UNKNOWN，极大打印寿命需单独辨识

分支 `feature/dgb-robas-data-builder-v1`，代码业务基线 `7344a7072f5c6fe83479d98a125873e8561ffd1e`。实现文件 `src/bearing_agent_system/robas_dgb_input.py`、`tests/test_robas_dgb_input.py`。文档同步涉及 PROJECT_MANUAL、00_MASTER_PLAN、PROJECT_CHANGELOG、DGB_ROBAS_QUASI_STATIC_INPUT_MATRIX。

## 2026-11-27 · Bearing Agent 独立执行与结果提取

日期 | PR/Commit | 修改模块 | 修改原因 | 实际变化 | 测试结果 | 项目影响
---|---|---|---|---|---|---
2026-11-27 | 本地未提交，新 PR 尚未创建，业务基线 #11 / c9576454f73c02c46c732472ca5ea57216d9057a | DGB 几何、DATA 构造、Windows 执行、OUT 解析、候选结果 | 在同一项目完成真实计算，消除输入构造内的几何重复 | 从 CALC-01 和 CAD 提取已有实现，按单列 DGB 内置寿命协议连接。哈希绑定每次独立运行，逐格标记 IH 极大打印值 | 本分支离线 pytest 335 通过，5 项付费 live 未运行；Ruff 通过；独立 wheel 环境在 Windows 实跑基准、VG32、VG46、IH 部分命中和退出 408 的对照，五组 OUT 均与各自历史样本逐字节一致 | StateManager 和会话合同保持原有职责，候选计算可由 CLI/Python 调用。工程收敛判据与寿命模型适用性待核实

分支 `codex/dgb-independent-solve`。移植来源分别为 Agent CALC-01 的 `05e540e7cd5a8509a2c07c071eae00b120682f59` 和 Bearing_CAD #99 的 `ed67cbee78ce8d43aead50ae5a644ea25ace233a`。本次代码位于 src/bearing_agent_system 的 dgb_geometry.py、robas_dgb_input.py、robas_solver.py、robas_results.py、robas_solve.py。测试文件为 tests/test_calc01_dgb_geometry.py、tests/test_robas_dgb_input.py、tests/test_robas_static_results.py。README、PROJECT_MANUAL、00_MASTER_PLAN、PROJECT_CHANGELOG 同步更新。真实计算证据位置见说明书。

## 2026-11-28 · 本地固定 EXE 与算例目录

日期 | PR/Commit | 修改模块 | 修改原因 | 实际变化 | 测试结果 | 项目影响
---|---|---|---|---|---|---
2026-11-28 | 无新 GitHub PR，未提交，业务基线 c9576454f73c02c46c732472ca5ea57216d9057a | robas_solver.py、robas_solve.py、test_robas_dgb_input.py | 每次候选重复复制 EXE 和 DATA | 从项目本地资源目录执行已验证 EXE，回执保留绝对路径和哈希。候选输入与计算结果在同一新目录；历史 DATA 支持隔离回放 | 本机 pytest 336 通过，5 项付费 live 未运行，Ruff 通过；五组 Windows EXE 实算复现，另验默认资源路径 VG32 32.74 W | 下游从 run_directory 读清单和结果。草案内容、几何和模型选项沿用原合同
2026-11-28 | 同上 | .gitignore、scripts/debug_pr03_embedding.py、src/bearing_agent_system.egg-info、README、PROJECT_MANUAL、00_MASTER_PLAN、PROJECT_CHANGELOG | 将原版二进制与目录数据留在本机，整理开发文件 | 屏蔽 local_resources、egg-info 和 build；取消跟踪已有打包元数据；手动诊断脚本移入 scripts | git check-ignore 核对 EXE 和两个 CSV，独立环境 wheel 重装成功 | 从 Git 安装后需在本机配置原版资源

分支 `codex/dgb-independent-solve`。工作区外部验收脚本 `../runs/agent_only_acceptance/final/verify.py` 已按固定 EXE 路径及单层算例布局更新。原版资源文件内容按验收清单 SHA-256 核对。完整证据见项目说明书。

## 2026-11-28 · 独立计算分支提交记录

日期 | PR/Commit | 修改模块 | 修改原因 | 实际变化 | 测试结果 | 项目影响
---|---|---|---|---|---|---
2026-11-28 | 无新 PR，`20f1b5c6af30d43769923797caacf037159973fe` | 上述几何、DATA、执行、解析、测试、文档及打包清理 | 将已验收的本地工作登记到用户指定分支 | `feature/caculate` 收录上述两节标为未提交的改动，业务基线为 `c9576454f73c02c46c732472ca5ea57216d9057a` | 在实现提交上复跑离线 pytest，336 通过，5 项付费 live 未运行，Ruff 通过。Windows EXE 证据沿用前节记录 | 分支包含代码和测试，原版 EXE、物性库、运行结果保存在本机

## 2026-11-29 · PR-OPT-01，GitHub #12

日期 | PR/Commit | 修改模块 | 修改原因 | 实际变化 | 测试结果 | 项目影响
---|---|---|---|---|---|---
2026-11-29 | #12 / `a78199a5ec6214b5d1dc1cfb935cc59d7097b837` | dgb_geometry.py、test_calc01_dgb_geometry.py | 节圆有余量时保持架内径处仍可能发生兜孔相交 | 按 StraightPocketCage.cs:257–260 增加内径桥厚及定义域、正值检查 | 几何及 DATA 专项 53 通过，全量离线 347 通过、5 项 live 未运行；Ruff、diff 检查通过，VG32/VG46 离线 DATA 哈希复现 | DATA 和对话接口沿用原合同。几何层可拒绝原先遗漏的非正桥厚，制造与性能仍待独立校核

分支 `feature/opt-01-dgb-geometry-prescreen`，目标 `feature/caculate`，业务基线 `c872dc593bc73a19077801afd187f0d02ceed150`。本次未调用原版 EXE 或付费 API。说明书仅同步本项进度与工程限制。

### PR #12 规则版本修订

日期 | PR/Commit | 修改模块 | 修改原因 | 实际变化 | 测试结果 | 项目影响
---|---|---|---|---|---|---
2026-11-29 | #12 / `00f72e568c75fcd2a3fededd32cb8b7e7e0f1099` | dgb_geometry.py、test_calc01_dgb_geometry.py、PROJECT_MANUAL.md | 新增内径桥厚校验需要独立的规则标识 | 派生结果 rule_id 升为 robas-dgb-c0-source-v2；测试断言具体版本，说明书分别定义两个几何指标 | 专项 53 通过（含 Z=7/8/9），全量离线 347 通过、5 项 live 未运行；Ruff 和 diff 检查通过；VG32/VG46 两份 39 行 DATA 离线重建后逐字节匹配历史输入 | 下游可通过结果的 rule_id 识别该版本；制造壁厚与强度需另行校核

分支 `feature/opt-01-dgb-geometry-prescreen`，目标 `feature/caculate`，修订前 HEAD 为 `c9d6bc177554a8e71e6748343c26e349dd269c8f`。本次未运行 RoBAS EXE。

## 2026-11-29 · PR-OPT-02，GitHub #13

日期 | PR/Commit | 修改模块 | 修改原因 | 实际变化 | 测试结果 | 项目影响
---|---|---|---|---|---|---
2026-11-29 | #13 / `a76c0bb77a8a71cc5b13e5c67a848cc42281afb3` | dgb_prescreen.py、dgb_prescreen_cli.py、robas_dgb_input.py、test_dgb_prescreen.py、PROJECT_MANUAL、00_MASTER_PLAN | 确认的外形和用户几何要求需要转换为后续单候选计算可用的候选集合 | 按条件区间生成五元组，复用 OPT-01 和 DATA 候选检查，保留原值、有效几何与首因统计，按几何覆盖压缩 | 专项 80 通过，离线全量 374 通过、5 项 live 未运行；Ruff 和 diff 检查通过；宽窗和窄窗入池共 1060 个均通过独立几何复查，每个池各一条配完整草案生成 39 行 DATA | 报告区分预筛、制造状态与性能约束；Agent、求解器和 DATA 数值映射保持原有接口

分支 `feature/opt-02-dgb-prescreen-pool`，目标 `feature/caculate`。起点为 #12 合并提交 `c77f3acf3b95d8d885157c6de030dd04fa9d749e`；#12 合并前已核对 HEAD `68e9c5bbeaa517de5e715d47756841372b158bd8` 及 GitHub CI 成功。#13 的本机证据位于联调工作区 `runs/opt02_prescreen_20261129/{wide_final,narrow_final}`。本轮未执行 EXE、付费 API 或真实性能迭代。

## 2026-11-29 · GitHub #13，OPT-02 目录球径与窄区间补点

日期 | PR/Commit | 修改模块 | 修改原因 | 实际变化 | 测试结果 | 项目影响
---|---|---|---|---|---|---
2026-11-29 | #13 / `0bf644cff22020b8b67eadf83a09f9f5630169f2` | dgb_geometry.py、dgb_prescreen.py、dgb_prescreen_cli.py、test_dgb_prescreen.py、PROJECT_MANUAL、00_MASTER_PLAN | 用户确认首轮采用离散目录球径、条件网格和漏采补点 | 按同一保持架 getter 先排除超宽球径，独立枚举曲率和整数 Z，2 mm 节圆网格缺点时在 0.01 mm 可表示区间补点。记录已确认钢球材料、目录与宽度筛选、球距和完整几何首因 | 专项 88 通过，离线全量 382 通过、5 项 live 未运行，Ruff 和 diff 检查通过。真实目录的粗、细网格分别完整枚举 116620、357343 个五元组，各选出并逐一复核 1000 个候选，各用一个非整数目录球径候选离线构建 39 行 DATA；窄窗 16 组补点、176 个通过 | INTEGRATION_TESTED；Agent 状态、DATA 映射和几何规则版本沿用既有合同。材料对应规格的供货状态待核实，本轮未执行 EXE 或付费 API

分支 `feature/opt-02-dgb-prescreen-pool`，基线 `239848eba13fad8e81c5b20ceb270ad4d6dddf9d`，PR 目标 `feature/caculate`。以上统计适用于 `dgb-prescreen-grid-v2`。前一条记录中的随机采样统计属于旧版本。可复现配置、两档网格和窄区间输出保存在联调工作区 `runs/opt02_grid_review_20261129/`。

## 2026-11-30 · 草案驱动的 DGB 直接搜索与推荐

日期 | PR/Commit | 修改模块 | 修改原因 | 实际变化 | 测试结果 | 项目影响
---|---|---|---|---|---|---
2026-11-30 | 独立本地分支，尚未创建 GitHub PR / `ce9df9a60578c10d015098b26adcc6fa6d919bf0` | dgb_direct_search.py、dgb_prescreen.py、test_dgb_direct_search.py、PROJECT_MANUAL、00_MASTER_PLAN | 固化全网格实算与少于十个方案的选取依据 | 保存草案、资源指纹和逐次回执；按实际结构组取两点，局部搜索结合全局补点，再针对有希望的候选补齐单步邻点 | 专项 94 通过，全量离线 388 通过、5 项 live 未运行；Ruff 与 diff 检查通过。真实原版资源下 1917 次调用、345 个两项达标、5 项推荐，逐一核对推荐及邻点的输入和输出哈希 | 复用既有草案、几何算法与单候选求解。新输出目录保留审查证据，部件体温待热验证。

分支 `codex/dgb-direct-search`，业务基线 `9bfbe566eb3ddd6580a7ab18ac5a2d2196d81b72`（GitHub #13 的头提交）。先前试验在 2000 次预算内有 389 个两项达标，但按大批次分配验证后无完整合格邻域。现版以单个邻域为单位完成补算后重新分配预算，实算见 `runs/direct_search_release_20261130/focused`。不同实算不合并计数，仍无全局最优或制造合格结论。

## 2026-11-30 · 80% 邻域通过比例与穿插复核

日期 | PR/Commit | 修改模块 | 修改原因 | 实际变化 | 测试结果 | 项目影响
---|---|---|---|---|---|---
2026-11-30 | 无独立 GitHub PR / `a4b24455ef59e2f63239c69f7c693b0425442342` | dgb_direct_search、对应 pytest、PROJECT_MANUAL、00_MASTER_PLAN | 允许部分单步变化超限，并按证据触发复核 | 分母使用完整可行邻域，采用整数上取整的 80% 门槛，单列全通过及缺失/超限，搜索中补点，按清单变化或预算停止 | 专项 13 通过，全量离线 395 通过、5 项 live 未运行，Ruff、diff 通过；正式 Windows 原版 2000 次调用产生 5 个推荐，已核对清单及测得邻点的 DATA/OUT 哈希 | 对话、几何和求解器调用契约沿用之前实现，历史 100% 验收仍保留。离散邻域通过比例不能用于制造可靠度判定。

分支 `codex/dgb-direct-search`，修改前 `06e55ad33b329d06551f4a4f86f815f3b0b99bd5`。新版本实算目录 `runs/direct_search_release_20261130/ratio80_final`；历史调用回放及开发期试跑与正式验收分别统计。

## 2026-12-06 · 本地冗余清理

日期 | PR/Commit | 修改模块 | 修改原因 | 实际变化 | 测试结果 | 项目影响
---|---|---|---|---|---|---
2026-12-06 | 无 GitHub PR，未提交，业务基线 674d7341fba48f431ff59885750abdd89b1ddba1 | robas_dgb_input.py、robas_dgb_cli.py、robas_solve.py、dgb_direct_search.py、test_robas_dgb_input.py、PROJECT_MANUAL.md、PROJECT_CHANGELOG.md | 重复读油库、相同搜索结果重复评审、求解层反向依赖 CLI | 材料和油品共用目录读取；模板哈希归属 DATA 模块；每批复用最新评审与清单 | 本地 Windows，397 项离线 pytest 通过、5 项 live 未运行，Ruff 通过。比对 5 份真实案例 DATA 字节，回放 2,000 次历史结果，全部批次计划、统计、邻点及推荐一致（耗时字段除外）。本轮未重新运行 EXE | 单候选和批量调用沿用相同的数据协议，公开命令行入口保留，未修改对话状态写入。 |

分支 `codex/dgb-direct-search`。本次完成度 INTEGRATION_TESTED。
上述本地清理已提交为 `022ea48a20afcac943951b0351e71bbc3a04f2de`。

## 2026-12-07 PR-15: Supervisor and requirement handoff

Baseline 75f0035: 396 passed, 1 skipped (optional installed-resource check), 5 live deselected;
Ruff passed. Inspected Conversation/Brief/store/checks, prescreen, direct search, DATA/solver/parser,
related tests and field/architecture documents. Reused all existing business/solver logic.
Section 22 corrected: integration branch, LLM Supervisor, evidence + LLM Validation, four PR gates.
Added only supervisor.py (finite decision schema/prompt) and workflow.py (serial graph/admission).
Tool trace carries requested revision; stale signals and failed turns cannot start a run.
No duplicate parameter model/database/agent hierarchy. No solver is called in PR-15.
Verification: test_workflow plus full offline pytest, Ruff, git diff --check. See PR for exact results.
Self review: numerical facts remain deterministic; LLM actions cannot bypass gate; exceptions stop.

## 2026-12-07 PR-16: Design Agent and candidate handoff

New design_agent.py is needed to own the deterministic design stage and persist its full pool.
It reuses build_dgb_candidate_pool(full_grid=True); graph state holds only directory/count/status.
Existing dgb_direct_search.optimize accepts optional candidate_pool=(records, report), checks
brief/grid identity once and retains default generation/CLI behavior. No search algorithm changed.
workflow.py routes an admitted request to an explicitly supplied DesignAgent; empty/truncated/error
spaces stop. Files: design_agent.py, workflow.py, dgb_direct_search.py, corresponding tests and docs.
Baseline: 403 passed, 1 skipped, 5 live deselected. Targeted legacy/prebuilt regression passed;
full offline, Ruff and diff checks required before merge. Self review: no duplicate pool generation,
no automatic range expansion, no new data model/database. API/EXE are PR-18 acceptance work.

## 2026-12-07 PR-17: Optimization and Validation Agents

Baseline 407 passed, 1 skipped, 5 live deselected. Added optimization_agent.py to consume the
persisted pool with unchanged optimize and summarize existing receipts. Summary is algorithm-neutral
(phase/counts/limits/improvement/candidates/history references); it can be supplied to later stage
validation without an internal-round protocol. Failure retains partial receipts and still permits
final validation. No-feasible candidates are normal evidence, not an adapter exception.
Added validation_agent.py: immutable deterministic evidence status plus structured LLM observations
and recommendations, JSON/Markdown reports. Metrics completeness and existing two_pass receipts
are checked without recomputing constraints. LLM failure retains deterministic evidence.
workflow.py adds optimization/validation/final Supervisor nodes. Normal transitions avoid repeated
LLM routing; exceptional outcomes permit only pause/ask/finish, never automatic redesign.
Files: those three modules, test_validation_agent.py, test_workflow.py and project docs.
Self review: no numerical algorithm, solver, parser or constraint evaluator rewritten; no new DB.

## 2026-12-07 PR-18: CLI complete workflow and real acceptance

Baseline413 passed,1 skipped,5 live deselected. chat_cli now instantiates exactly five Agents,
accepts search/resource/reference/catalog/run paths, renders candidates/metrics/limitations and
supports /result. Final answers and result paths return to original ConversationStore.
No new history database. Full pool remains on disk and optimize still uses its original evaluator.

Real tests exposed missing slot tool examples, unsupported natural curvature synonyms, an old
write-repair trigger on launch-only confirmation and Windows long output paths. Fixed only these
observed issues: structured tool guidance, two synonyms, launch receipt repair exclusion,
short workflow IDs and configurable short output directories. Rejected parameter paths persist in
existing turn traces and block launch until valid correction, preventing unintended unconstrained runs.
Summary now distinguishes zero computation from evaluated infeasibility and reports configured-space
exhaustion, so LLM analysis does not mistake remaining budget for incomplete enumeration.

Actual files: chat_cli.py, workflow.py, conversation_store.py, agent_prompt.py, agent_tools.py,
parameter_catalog.py, reply_guard.py, optimization_agent.py, validation_agent.py, corresponding tests,
examples/mvp_live_acceptance.py, examples/mvp_demo_search_config.json, scripts/start_mvp_chat.ps1,
CI branch/help check, README, MASTER_PLAN, PROJECT_MANUAL and MVP_ACCEPTANCE.md.

Final Windows real DeepSeek+RoBAS evidence: D:/RotorStudio/bearing_mvp_acceptance/live08,
3/3 parsed/usable/numerically feasible,2 recommendations,23.23W/779.9MPa preferred,all convergence
UNKNOWN and thermal constraint unverified. DATA hashes/OUT/unique calls independently asserted.
This is a 3-candidate user-locked grid, not unrestricted global optimization or engineering approval.
Full offline with original template425 passed,zero skipped,5 live deselected; paid API regression5 passed.
Three additional real Supervisor refusal/hypothetical/update-only checks passed.
Ruff and diff checks passed. Detailed commands, failure evidence, ownership and review in MVP_ACCEPTANCE.
Self review accepted: no extra Agents, no numerical algorithm rewrite, no autonomous retry/redesign,
no secrets/resources committed. All integration remains on feature/mvp-multi-agent-workflow.

## 2026-12-07 · CLI live progress

Adds optional on_progress callbacks and one stdlib CLIProgress renderer. Shows stage start/end,
model/resource/design waits, total/stage duration, completed vs ordered-saved receipts, budget use,
feasible/infeasible/unusable counts, observed best power, supported recommendation count and exact
stop reason. Terminal refresh1s, redirected summaries5s plus immediate milestones. No global percent
or guessed ETA. Demo and local launch budget5000; legacy numerical defaults and search policy stay.
Modified workflow/chat/design/optimization wrappers, direct-search observational hooks, one new
progress.py, tests/test_progress.py, live acceptance example and docs. No new dependency/history DB.
Baseline424 offline passed,1 optional reference skip,5 live deselected; Ruff passed.
Final full offline with original DATA429 passed,5 live deselected; observer-vs-baseline delayed-worker
comparison preserves ordered histories/numerical output excluding seconds. Other tests cover 5000
notification throttling, no fake percent, no-feasible display, terminal cleanup and observer errors.
Real DeepSeek+Windows EXE progress acceptance passed with budget5000 and configured space3:
3 actual solves,2 recommendations,space exhaustion correctly reported. Evidence progress01.
Self review: progress does not drive routing or selection, callbacks do not enter graph state,
no automatic retry/redesign; existing user work and old branches preserved. Details in MVP_ACCEPTANCE.
