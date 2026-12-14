> Current MVP decisions: [Master Plan section 22](00_MASTER_PLAN.md#22-mvp-multi-agent-workflow-2026-12-07-current-decisions). Historical single-agent scope below is superseded for PR-15 to PR-18.

# 项目事实说明书

最近更新于 2026-11-29。Windows 计算入口与验收结果见本文末节。本文只记录本次核实的代码事实与验证范围；设计规范见总控和 v2 合同，不建立平行架构。

独立计算基线分支为 `feature/caculate`，独立计算实现提交为 `20f1b5c6af30d43769923797caacf037159973fe`，业务基线为 `c9576454f73c02c46c732472ca5ea57216d9057a`。固定原版 EXE 与 39 行 DATA 的 Windows 调用已达到 REAL_ENV_VERIFIED。会话直接启动计算的命令尚未实现。

## PR #7 历史基线与当时状态

- 仓库：GB412/bearing_agent_system；分支：`feature/pr03-engineering-knowledge`。
- 精确业务基线 SHA：`2ebc001ef9a42ad1926bef26cc58497f0c6fc39a`。
- 当前修改：**未提交**；GitHub PR #7（用户层字段收敛，不是项目阶段 PR-07）。
- `DGBDesignBrief/v2` 保留14个必需字段：d/D/B、ni/no、Fr/Fa、Top，内外圈/钢球材料、保持架材料、润滑方式和润滑剂。
- 保持架类型、游隙、配合已从模型、白名单、缺项和推荐入口删除；知识仍可解释这些概念。
- 旧 v1/v2 会话不兼容、不迁移；使用新的数据库验证。未修改或清理旧 SQLite。

## PR #7 当时的进度与完成度

| 范围 | 完成度 | 证据与限制 |
|---|---|---|
| 本次字段删除与14项合同 | UNIT_TESTED | 本地完整离线 pytest：197 passed，5 deselected；Ruff通过 |
| 单Agent、状态底座及三个工具 | IMPLEMENTED | `src/bearing_agent_system`；本次离线回归覆盖调用链，未重新验收真实模型 |
| 当前版本真实对话体验 | 待核实 | 本次未运行付费API，不能以离线 scripted model 代替真实模型验收 |
| 独立最终检查/导出和完整RoBAS适配 | NOT_IMPLEMENTED | 当前草案仍为 DRAFT_ONLY / NOT_ASSESSED |
| 计算配置工程适用性 | 待核实 | 未运行RoBAS EXE，未做工程审核 |

使用 NOT_IMPLEMENTED、IMPLEMENTED、UNIT_TESTED、INTEGRATION_TESTED、REAL_ENV_VERIFIED、ENGINEERING_REVIEWED 描述具体范围；本次不宣称达到真实模型或工程验收。

## PR #7 当时的问题与后续影响

- 保持架分析构型、freeIntCls、raceFit1/2由后续计算层配置，当前用户层删除不代表其工程适用性已验证。
- 旧会话不在本次兼容范围；没有新增迁移流程。
- 当前三工具与后续独立推荐/最终导出工具按架构文档分阶段实施；不自动开始下一PR。
- 参数受信写入、推荐采纳与约束来源保护继续保留；没有修改优化算法、RoBAS、Bearing_CAD或原始资源。

相关文档：[总控](00_MASTER_PLAN.md)、[v2合同](agent/DGB_DESIGN_BRIEF_V2_FIELD_CONTRACT.md)、[架构](agent/CONVERSATION_AGENT_V1_ARCHITECTURE.md)、[变更记录](PROJECT_CHANGELOG.md)。

## 2026-11-26 · GitHub PR #11 的 Windows 原版联调

本节更新上表中有关 RoBAS 适配器的历史状态。分支 `feature/dgb-robas-data-builder-v1` 的实现提交为 `316d425a70bb2c53a78ce603ef83e8fb93146a49`。与 Bearing_CAD #99 的 `ed67cbee78ce8d43aead50ae5a644ea25ace233a` 配对验证。

| 范围 | 当前证据等级 | 证据 |
|---|---|---|
| 39 行 DGB 内置寿命协议、草案生成与 EXE 通路 | REAL_ENV_VERIFIED | Windows x86 RoBAS 8.11 历史基准逐字节复现，65.33 h、3092 W、11 球。新草案识别 12 球。|
| 工作温度动力黏度写入保持架 | REAL_ENV_VERIFIED | rec 7.0 对应界面选项为 2 时分别写 rec 10.6 两列，VG32 / VG46 同工况总功耗为 32.74 / 40.43 W。manifest 列出实际写入字段。|
| 球/滚道 EHD 油品替换 | NOT_IMPLEMENTED | 此 profile 的 OUT 打印 MIL-L-7808，目录油品缺压力黏度与牵引模型标定数据。|
| 新案例 IH 寿命的工程适用性 | 待核实 | 工作游隙 −0.1101 mm，IH 打印 9.999E+99 h。诊断副本仅将极限应力修正因子从 1 改到 0 后显示 6.015E+06 h。两项均未获得工程验收，收敛状态 UNKNOWN。|

原始输入、输出与回执留在验收机 `D:\RotorStudio\robas_dgb_validation\runs\acceptance_report.md`。后续消费 manifest 时应检查 `lubricant_data_fields` 以识别实际界面。

## 独立计算入口

2026-11-27，分支 `codex/dgb-independent-solve`。业务基线为 GitHub #11 本地提交 `c9576454f73c02c46c732472ca5ea57216d9057a`。本节记录本分支的 Windows 单列深沟球准静态计算。

对话默认在启动目录的 `.bearing_agent/brief.sqlite3` 中按会话保存 DGBDesignBrief/v2。`/brief` 显示的预览中，`brief` 对象可单独保存为 CLI 所需的 JSON；Python 调用方也可直接传入 `service.get_brief(session_id)` 返回的草案对象。使用草案计算时，所用尺寸、工况、材料与油品牌号均须已经确认。候选文件示例为 `{"Dw_mm":15.0,"Z":12,"Dpw_mm":80.0,"fi":0.52,"fo":0.54}`。若草案锁定了某个变量或限定范围，候选必须满足它。执行一次计算需本地原版 RoBAS_Resources（exe 和物性 CSV）及经过哈希核验的 43 行源模板。生成的 39 行输入采用内置寿命模型。计算通过 CLI 或 Python 显式启动，对话状态的写入仍由 StateManager 管理。

以下 PowerShell 命令在本次验收机上可直接复算。换机时安装本项目并将资源、模板、草案和输出位置指向本机文件。

```powershell
$validation = 'D:\RotorStudio\robas_dgb_validation'
$runs = Join-Path $validation 'runs'
Set-Location "$validation\agent"
& "$validation\.venv-agent-only\Scripts\python.exe" -I -m bearing_agent_system.robas_solve `
    --brief "$runs\brief_VG32.json" --candidate "$runs\candidate.json" `
    --reference-data "$runs\agent_only_acceptance\final\reference43.txt" `
    --out "$runs\manual_candidate"
```

Python 入口为 `bearing_agent_system.robas_solve.evaluate_dgb_candidate(brief=..., candidate=..., resources=..., reference_data=..., output_dir=...)`，其中 brief 为 DesignBrief 对象，其余路径使用 pathlib.Path。仅复算已有 39 行 DATA 时，使用 `--input DATA.txt --resources ... --out ...`。

从项目根目录运行时默认使用 `local_resources/RoBAS_Resources/exe/RoBAS_v2.exe` 及同资源根目录 `Resource/` 的两个物性 CSV。该目录由 Git 忽略，命令也支持用 `--resources` 指定其他位置。每次调用记录固定 EXE 的路径和哈希。草案模式直接在新建的 `run-…` 中写入 brief.json、candidate.json、DATA.txt、input_manifest.json 与 field_diff.json。回放已有 DATA 时将外部输入复制一份至新目录，以保存本次输入。返回的 `run_directory` 指向真实执行目录，含实际 DATA.txt、OUT.txt（若生成）、solver_probe_report.json、evaluation.json，解析成功时另有 parsed_results.json。该目录的评价结果含总功耗（W）、内外圈峰值接触应力（MPa）、工作游隙（m）、分模型分部件基本寿命（h）、非有限值证据条数。解析结果提供逐球接触量与原始表格。后续消费应先检查运行状态，再逐个读取所需指标的状态及单位，寿命模型的工程适用性仍待评定。

| 项目 | 完成度 | 证据或待解决问题 |
|---|---|---|
| 草案、材料和油品查库、五变量、39 行 DATA、原版 EXE、结果提取 | REAL_ENV_VERIFIED | 独立安装包环境运行，无法导入 bearing_cad。历史算例与新设计 VG32、VG46 的 DATA 和 OUT 哈希均与已有实算一致。总功耗分别为 3092、32.74、40.43 W。 |
| CALC-01 几何复用 | UNIT_TESTED | DATA 构造器消费同一份几何，几何量在映射时转为 m。原单列内圈类先读取已舍入沟径再派生挡边。Dw=15.007、Dpw=80 时 .NET 复核内圈挡边为 70.99 mm。 |
| IH 特殊值、失败回执 | REAL_ENV_VERIFIED | IH 基本寿命逐格保留原文，打印 9.999E+99 的格返回 IH_LIMIT_SPECIAL 和空数值。部分命中案例保留整套 8.073E+24 h。进程返回 408 时保留 OUT 和回执，metrics 为空。 |
| 寿命或接触性能的工程验收 | 待核实 | 收敛仍为 UNKNOWN。VG32/VG46 的油品映射限于已验证的保持架界面。需按工况审查工作游隙、应力及各模型适用性，才能用于设计决策。 |

五组复算的输入、输出、EXE 哈希、运行目录和命令位于验收机 `D:\RotorStudio\robas_dgb_validation\runs\agent_only_acceptance\final\acceptance-2a7f6c1252034ff684d2363d0655440e.json`。同目录 verify.py 可在独立安装环境中用 `python -I verify.py` 重跑五组对照，生成新的回执。

2026-11-28 固定 EXE 验收达到 REAL_ENV_VERIFIED。离线 pytest 336 通过，5 项付费对话测试未运行，Ruff 通过。历史基准、VG32、VG46、IH 单项特殊值、退出 408 对照的五组实算 OUT 均与旧证据一致。新验收记录位于 `runs/agent_only_acceptance/final/acceptance-6bcd89f2fb0f432e95e2a699591c6b19.json`（相对联调工作区）。

## PR-OPT-01 保持架几何（GitHub #12）

| 范围 | 完成度 | 依据与工程限制 |
|---|---|---|
| StraightPocketCage 内径处兜孔桥厚 | UNIT_TESTED | 规则 `robas-dgb-c0-source-v2` 分别校验两项指标：`adjacent_pocket_bridge_mm` 是节圆上相邻球心弦长扣除兜孔直径后的裕量；`inner_diameter_pocket_bridge_mm` 是原版 CalculatePocketThickness 在保持架内径处算得的桥厚。两者均为正仅通过名义几何检查，制造最小壁厚及强度仍须另行校核。专项与全量离线结果见变更记录。 |

## OPT-02 五变量离线候选池

完成度为 **INTEGRATION_TESTED**。调用 `build_dgb_candidate_pool(brief, config, ball_catalog=None)` 返回候选列表和统计报告。输入只需已确认为精确值的 d/D/B（mm）。性能约束原样记入报告，制造状态为 `UNVERIFIED`。下游一次计算应传候选的 `raw_candidate`；`effective_geometry` 用于核对实际几何，`geometry_key` 仅标识同规则下的几何。

安装本项目后，将下面的 JSON 保存为 `brief.json`。工作区中已有的完整 DGBDesignBrief/v2 也可直接使用。

```json
{"dimensions":{"d_mm":{"value":50,"unit":"mm","confirmed":true,"source":{"kind":"user"}},"D_mm":{"value":110,"unit":"mm","confirmed":true,"source":{"kind":"user"}},"B_mm":{"value":27,"unit":"mm","confirmed":true,"source":{"kind":"user"}}}}
```

### 目录与网格

默认规则为 `dgb-prescreen-grid-v2`，几何规则沿用 `robas-dgb-c0-source-v2`。从项目目录运行 CLI 会优先使用显式的 `--ball-catalog`，否则查找本机 `local_resources/RoBAS_Resources/Resource/BallDB.csv`。Python 调用方通过第三个参数传入目录路径。目录及原版资源由本机提供。

1. 球径探索窗为 `[(D−d)/6, 5(D−d)/12]`。在窗内枚举目录公称球径，按原有保持架 getter 舍入检查 `cage.width_mm < B`。已确认的锁定和边界优先，已知同尺寸完整参考组单独标记并复核。传入目录即使用其实际尺寸，空目录或无匹配不会触发连续采样。省略目录且本机未配置时可运行几何演示，取窗内含端点的九个等分布点，报告标为 `NO_CATALOG_EXPLORATION`。
2. 内外圈曲率各自按默认窗 [0.52, 0.58] 枚举，默认步长 0.02，可配置 0.01。两轴独立，保留指定窗口的端点。对每组计算节圆的严格条件区间，与草案边界求交，只取零点对齐的 2 mm 网格。若有区间却漏采，取可表示的 0.01 mm 刻度中点之一。空交集和源精度下无取值分别报告 `EMPTY_DPW_INTERVAL` 和 `NO_REPRESENTABLE_DPW`。
3. 枚举软件支持的整数球数，先按相邻球心距筛选，再复用完整几何、内径桥厚和 DATA 入口检查。每个完整五元组占用一次 `sampling_budget`。不同球径轮换访问，`seed` 固定遍历与代表选样顺序。默认预算 500000，最多 600000 次尝试，池上限 1000。仅 `SPACE_EXHAUSTED` 表示配置网格枚举完毕。按有效几何去重，按 Z 分层及连续参数分桶压缩；压缩数量单独统计。
4. 候选与报告带已确认的草案球材料 ID。目录只证明公称尺寸，`material_size_availability` 和制造状态均为 `UNVERIFIED`。寿命等性能约束为 `NOT_EVALUATED`。

### 离线复现与进度

下面两套配置均使用 50×110×27 mm 外形及原版球径表。工作目录有默认目录文件时可省略 `--ball-catalog`。

```powershell
'{"seed":42,"curvature_step":0.02}' | Set-Content -Encoding utf8 coarse.json
'{"seed":42,"curvature_step":0.01}' | Set-Content -Encoding utf8 fine.json
python -m bearing_agent_system.dgb_prescreen_cli --brief brief.json --config coarse.json --ball-catalog BallDB.csv --out coarse_pool
python -m bearing_agent_system.dgb_prescreen_cli --brief brief.json --config fine.json --ball-catalog BallDB.csv --out fine_pool
```

输出目录须为新目录。`prescreen_candidates.jsonl` 保留五个原始变量和有效几何。`prescreen_report.json` 分开记录球径窗、宽度排除的球径、已访问的节圆数、球距排除的组合数、补点组数、完整五元组首因、去重和压缩。预算提前终止时，只报告实际访问的范围。

| 范围 | 完成度 | 实际证据 |
|---|---|---|
| 条件网格到代表池、原值交接 | INTEGRATION_TESTED | 两组均由 152 个目录尺寸得到窗内 42 档，宽度检查后 40 档。曲率步长 0.02 / 0.01 各检查 116620 / 357343 个五元组，通过 114272 / 350133 个，各保留 1000。逐一复核两个池，各取一组离线生成 39 行 DATA。 |
| 窄节圆区间 | INTEGRATION_TESTED | 实测仅允许 19.05 mm 球、节圆窗 [80.4,81.2] 时，16 组曲率分别补入 80.80 mm，得到 176 个可行五元组。 |
| 待核实的问题 | 待核实 | 对应材料的供货、制造及性能需要独立证据。本轮限于离线几何与 DATA 兼容性。 |

修订前随机采样的历史验收数据见变更记录。

## 草案驱动的真实计算与候选推荐

入口为 `bearing_agent_system.dgb_direct_search`。Python 调用方可将 `service.get_brief(session_id)[0]` 直接传给 `optimize`；命令行接受同一份 DGBDesignBrief/v2 JSON。每次使用新输出目录，先保存草案、实际限值、预算、EXE/目录/模板哈希，再生成候选和实算回执。对话及 SQLite 仍由原有入口管理。

- 粗筛以已确认的 d/D/B 起步，同时尊重草案锁定值、几何边界和球径目录。优化读取去重后的完整网格。若粗筛本身被预算截断，显式提示增加网格枚举预算。
- 按实际存在的 (Dw, fi, fo) 分组，每组在归一化 (Z, Dpw) 上选最近均值的真实点，有第二个不同点时再选最远点。首批总数等于非空组数加至少有两个候选的组数。仅当四乘四个曲率组合均存在、每组至少两点时，它才等于 32 乘球径档数。预算不足覆盖这两批时报告所需次数。
- 硬条件来自草案或显式配置。两边同时给门槛时取较严格者。当前评价功耗和接触应力的上限，目标为最小化功耗。其他未支持的硬约束或目标会报错。指定部件体温上限时记录 UNKNOWN_PRESCRIBED，保留设定温度工况下的比较结果。
- 两批初始计算后，局部搜索、全局补点和邻点复核交替推进。每轮优先给接近入围的候选补查一个尚未实算的邻点，默认同轮最多约五分之一名额；连续两轮清单不变且未满时，也允许推进缺少更多证据的候选。候选调用在同一次运行内复用。预算只作为上限，清单已满且连续两轮不变时可以提前停止。
- 推荐要求自身通过功耗及应力两项，并有至少 ceil(0.8 × N) 个单步邻点的实算达标证据，N 为池内全部可行单步邻点数。N=0 时不入围。缺失、运行失败或超限均不能贡献通过数；尚未计算也不缩小分母。已证实达标或剩余点全通过也不能达标的方案结束专门复核。
- 默认至多五项，可配置 1～9。优先低功耗并排除直接相邻的重复推荐；清单有多个位置时给可用且结构有区别的全通过方案留一个位置。记录总数、通过数、未测邻点与已算未通过邻点的指标和裕量。邻域比例只用于当前设计网格。
- 50×110×27 mm 案例的 114272 个几何有 3～10 个单步邻点。对历史 1917 次真实调用离线回放，50 个候选已有足够证据达到 80%，其中 49 个已算完全部邻点，1 个仍有未测邻点。该回放验证选取策略，不衡量新调度实际节省的调用数。

在 Windows 联调仓库中，以下命令重建本例；使用新输出目录。材料库版本会改变实算，本例采用原历史资源。

```powershell
'{"power_limit_w":40,"stress_limit_mpa":790.3,"temperature_limit_c":100,"workers":6,"budget":2000,"shortlist_size":5}' | Set-Content -Encoding utf8 direct-config.json
python -m bearing_agent_system.dgb_direct_search --brief ../runs/brief_VG32.json --config direct-config.json --resources D:/RotorStudio/ui_rotorstudio-9857bcc7afce658be15dfd2b559a55cb12b55bbd/NetLib/RoBAS_Resources --reference-data ../runs/agent_only_acceptance/final/reference43.txt --out ../runs/my_direct_search
```

`candidates.csv`、`plan_*.json`、`evaluations.jsonl`、`evaluations.csv` 和 `rounds.json` 可用于回溯及画图。每个结果带父中心、选点原因、真实运行目录和功耗及应力裕量。`neighbor_review.json` 给出池内邻点 ID、已测及通过数。`shortlist.json` 是给用户的候选清单，同时保留邻点观测到的最高功耗。本版可保留中断前的回执，未实现断点续算。

| 范围 | 完成度 | 证据与问题 |
|---|---|---|
| 草案→全网格→真实直接搜索→邻域复核 | REAL_ENV_VERIFIED | 原版资源的 50×110×27 mm 案例产生 114272 个唯一候选，640+640 个首批点。历史 100% 规则下 1917 次调用后有 345 个两项达标，5 个方案自身及全部池内单步邻点通过。首选 28.14 W、741.2 MPa，7/7 个邻点通过。实算目录为联调工作区 `runs/direct_search_release_20261130/focused/`。当前温度边界只能用于指定温度下的比较，工程验收待核实。 |

80% 规则正式实算：同一原版资源和草案，2000 次调用（达到预算上限），356 个候选自身两项达标，输出 5 个。邻点通过数/总数分别为 5/6、8/9、6/7、7/8、6/7。复现目录为联调工作区 `runs/direct_search_release_20261130/ratio80_final/`，其中 `verified_neighborhoods.json` 记录全池邻点数量分布与已核对的最终推荐。部件体温仍待验证。

## 2026-12-06 · 本地代码精简

| 范围 | 进度 | 验证依据与待核实项 |
|---|---|---|
| 材料与油品查库、DATA 模板校验 | INTEGRATION_TESTED | 每次构建按名称各读一次材料和润滑目录。五个推荐方案重新生成的 DATA 与历史输入逐字节一致。 |
| 搜索轮次及推荐 | INTEGRATION_TESTED | 初始覆盖后评审一次，每批新实算完成后更新一次，下一轮和最终输出沿用这份结果。离线回放原 2,000 次求解回执，逐轮计划、邻点评审、停止统计和五项推荐均一致。 |

工程问题仍为最高部件体温待验证。本轮使用归档回执，新增变更的验证范围为离线集成。

## MVP Design handoff (PR-16)

`DesignAgent.run(brief, PrescreenConfig, ball_catalog=..., output_dir=...)` writes brief.json,
prescreen.json and candidates.jsonl to a fresh directory. READY requires a nonempty, exhaustive
full grid. EMPTY/TRUNCATED stops downstream work with the persisted report. The shared graph
passes pool_directory rather than records. `load_candidate_pool` restores the existing records/report
for `optimize(..., candidate_pool=(records, report))`. Legacy calls without that argument still work.

## MVP result analysis (PR-17)

OptimizationAgent accepts the pool directory and returns OptimizationSummary/v1 with counts,
feasible ratio, exceedance counts, first-feasible to best-observed power reduction, limits, selected
candidates and original history paths. Exceedance counts overlap; improvement is not an optimum proof.
ValidationAgent consumes that summary (including future phase summaries), creates validation.json
and validation.md, and separates deterministic status from LLM engineering interpretation.
UNKNOWN convergence, prescribed temperature and manufacturing/material availability remain explicit
limitations. No shortlist is reported as NO_SUPPORTED_RECOMMENDATION or NO_FEASIBLE_RESULT;
invalid selected metrics are INVALID_FINAL_EVIDENCE. No status grants engineering approval.

## 2026-12-07 当前可用入口

多 Agent CLI、启动方法、三轮演示、PR15–18数据流、实际文件清单与独立真实API/EXE证据，
统一见 [MVP使用与验收](MVP_ACCEPTANCE.md)。当前聊天入口已能完成完整设计流程。
真实验收只对明确锁定参数下的3候选空间作结论，不覆盖任意工况或工程批准。

## CLI实时反馈

当前MVP支持阶段提示、心跳、预算使用与真实求解结果统计。演示与本机启动配置上限5000，
允许原算法提前结束；旧SearchConfig默认值与历史案例不变。重启原聊天命令即可使用。
显示口径、真实进度联调证据和数值行为回归见[MVP使用与验收](MVP_ACCEPTANCE.md#实时进度回显2026-12-07)。
