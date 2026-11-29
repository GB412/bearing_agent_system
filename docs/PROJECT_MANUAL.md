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

宽窗示例 `wide.json`：

```json
{"seed":42,"sampling_budget":100000,"output_pool_max":1000,"max_attempts":200000,"dw_window_mm":[10,25]}
```

窄窗示例 `narrow.json`：

```json
{"seed":42,"sampling_budget":2000,"output_pool_max":60,"max_attempts":5000,"dw_window_mm":[17,19],"dpw_window_mm":[77,82],"fi_window":[0.52,0.54],"fo_window":[0.52,0.55]}
```

```powershell
python -m bearing_agent_system.dgb_prescreen_cli --brief brief.json --config wide.json --out wide_pool
python -m bearing_agent_system.dgb_prescreen_cli --brief brief.json --config narrow.json --ball-catalog BallDB.csv --out narrow_pool
```

输出目录须为新目录。窄窗复现使用原版 BallDB.csv 的 `diameter(mm)` 列；省略目录时同样可采样，标准球匹配标记为空。已确认的锁定或双侧范围优先于探索窗。默认球径窗为 `[(D−d)/6, 5(D−d)/12]`，fi、fo 分别在 [0.52,0.58] 探索，这些是采样设置。已知同尺寸参考优先纳入，并经过用户约束与同一几何检查。当前支持 d/D/B 与五变量的数值几何边界；无法解释的字段、单位、比较符和与源精度冲突的锁定值会报告明确错误。

每个完整五元组占用一次 sampling_budget。条件区间为空单独计数，max_attempts 限制总尝试数。通过 `derive_dgb_geometry` 后再检查 DATA 入口的球数和保持架宽度，并按有效几何去重；超出池上限时按整数 Z 轮换、在归一化连续变量分桶内选样。入池顺序用于覆盖，不能用来解释性能优劣。

- `prescreen_candidates.jsonl` 每行一组候选，含原始参数、有效几何、来源标记和几何键。
- `prescreen_report.json` 含配置、规则版本、首个拒绝原因及示例、压缩前后 Z 分布和候选池摘要哈希。每次尝试只记录首先触发的检查，报告的多原因计数为空。

两示例实测分别得到 93,469 / 1,967 个唯一可行几何，输出 1,000 / 60 个。所有入池候选均通过几何及 DATA 候选级条件复查。每组取一个候选配独立完整草案生成 39 行 DATA。该证据仅覆盖离线接口；装配、公差、强度以及工况下的寿命和功耗仍待评价。
