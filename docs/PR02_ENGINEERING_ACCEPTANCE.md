# PR-02 DGB 工程闭环验收

开发基线为 `feature/mvp-multi-agent-workflow` 的 `15776cb3c4e24d2df05a71d69cff3871fd15dd8b`。开发分支为 `codex/pr02-engineering`。本次验收使用手工定义的结构化任务和原版 Windows x86 RoBAS 8.11。

## 实际结果

带来源的全钢、混合陶瓷和 M50 三条路线各取 3 个合法粗样本。同一候选按两个明确工况依次调用求解器。本批 9 个候选有 18 次实际求解，全部得到可解析的核心结果。9 个候选均为 `CONDITIONALLY_FEASIBLE`，完全验证合格集为空。按包络体积和最不利工况的模型功耗得到 2 个条件化 Pareto 候选。

| 路线与候选 | D × B (mm) | Dw / Z / Dpw (mm、个、mm) | 包络体积 (mm³) | 名义工况功耗 (W) | 部分载荷工况功耗 (W) |
|---|---:|---:|---:|---:|---:|
| M50 `f38e0f6f` | 109.68 × 27.25 | 22 / 6 / 74.03 | 203956 | 56.04 | 38.73 |
| M50 `634f17e6` | 107.29 × 26.97 | 22 / 6 / 74.22 | 190876 | 56.08 | 38.71 |

内径固定 50 mm，初始游隙固定 0 μm。按 V2.0 案例统一使用环形包络体积 `π(D²−d²)B/4`，采用实际求解几何的有效尺寸，扣除中心孔并保留环形区域内的空隙。名义工况为 6000 rpm、5000/1000 N、固体给定温度 80 ℃。部分载荷工况采用明确声明的研究假设 5200 rpm、4500/850 N、75 ℃。外圈均固定。温度证据仍缺整体稳态热平衡，两个有限工况的结果也不足以证明整个连续转速区间达标。Pareto 席位和 0.04 W 功耗差仅反映本批取样和报告精度。

### 三条材料路线的共同几何对照

统一采用 50 × 110 × 27 mm、Dw 22.5 mm、6 球、Dpw 74 mm、fi=fo=0.52 以及同一名义工况。共用 C45-OVAKO 保持架、轴和壳体，VG32 目录油品，初始游隙 0 μm，内外圈配合输入分别为 50、10 μm。另用同一共同几何计算部分载荷工况。

| 路线 | 球材 | 套圈 | OUT 球／外圈／内圈密度 (kg/m³) | 功耗 (W) | 内／外圈峰值接触应力 (MPa) | 工作游隙 (μm) |
|---|---|---|---:|---:|---:|---:|
| 全钢 | 100Cr6-IBC | 100Cr6-IBC | 7830／7830／7830 | 83.58 | 2213／1676 | −53.53 |
| 混合陶瓷 | Si3N4-JTEKT | 100Cr6-IBC | 3200／7830／7830 | 63.39 | 2381／1798 | −31.75 |
| 高温钢材料路线 | M50-VIMVAR-NOMINAL | M50-VIMVAR-NOMINAL | 7972／7972／7972 | 71.29 | 2149／1628 | −53.32 |

三条对照的六个材料记录均通过来源准入。核对了 DATA `rec 8.x` 和 OUT 的物性回显。EXE 退出码、核心输出有效性、收敛和工程状态分别记录为 0、`VALID_CORE`、`UNKNOWN`、`UNVERIFIED`。上述工作游隙保留求解器符号，用于诊断。PR-01 历史算例则原样复算至 −112.3 μm，DATA 与 OUT 的 SHA-256 均和历史基准一致。

### 缓存、短路和异常

- 采用相同的显式 profile 及有效输入，从旧 `DesignBrief` 入口调用全钢对照，生成的 DATA 与新入口逐字节一致。旧入口命中同一缓存键，复用原始运行目录，没有再次启动求解器。原模板继承值与显式覆盖值如果产生不同 DATA 字节，沿用 PR-01 的缓存身份规则。
- 给研究任务增加一个刻意设置为 1 W 的功耗测试门槛。首个工况数值超限，第二个工况标记为 `SKIPPED`，其未执行项目保持 `UNVERIFIED`。这次重评直接使用缓存，工程状态仍为 `UNVERIFIED`。
- 历史异常对照仅将 PR-01 的 `freeIntCls` 显式设为 25 μm，两次均真实退出 408。两次均为 `MISS`，各有独立 DATA、部分 OUT 和 `severe (408)` 日志。此处的 25 μm 是异常复现条件，没有用于调整三条名义路线。新评价器的软件用例覆盖 `CALCULATION_INVALID` 及其排序排除。
- 验收程序总计 27 次 EXE 求解和 9 次缓存重评。18 次实算为粗采样多工况，6 次为共同几何对照，1 次为旧基准复算，2 次为 408 回归。缓存重评包括跨入口命中、功耗短路对照和 7 次寿命研究重评。

### 寿命与功耗研究复验

使用三条共同几何对照的真实缓存。预先固定整套轴承的 Current LP 基本寿命，以两工况最低值作为寿命最大化目标，以两工况最高功耗作为功耗最小化目标。研究寿命下限设为 500 h。

| 路线 | 最不利寿命 (h) | 最不利功耗 (W) | 研究 Pareto |
|---|---:|---:|---|
| 全钢 | 988 | 83.58 | 否 |
| 混合陶瓷 | 556.5 | 63.39 | 是 |
| M50 | 1316 | 71.29 | 是 |

三条路线在本研究任务中均为 `FULLY_VERIFIED_FEASIBLE`，正式工程状态仍为 `UNVERIFIED`，收敛仍为 `UNKNOWN`。将全钢对照的研究寿命下限设为 10000 h 后，首工况按 988 h 返回 `FAIL`，后续工况短路。需要验证整套稳态温度的原任务仍产生条件化结果。

## 工程模型与证据边界

### 材料

- Si₃N₄ 采用 JTEKT EXSEV Table 1-1 的轴承用名义值。写入 3200 kg/m³、320 GPa、0.29、3.2×10⁻⁶/K、680 J/(kg·K) 和 20 W/(m·K)。该条目限滚动体，资料未给这六项的温度曲线。实际批次、陶瓷球分级与滚动接触疲劳需单独验证。[JTEKT Table 1-1](https://www.jtekt.co.jp/products/bearing/en/support/catalog-download/uploads/catba004en.pdf#page=7)
- M50 的 7972 kg/m³、203.4 GPa 和 21–93 ℃ 平均 CTE 11.2×10⁻⁶/K 来自 Carpenter 表的名义数据。泊松比 0.28 取 NASA VIM-VAR M-50 列。比热 448.1 J/(kg·K) 和导热 25.0 W/(m·K) 取热处理 M50 的 20 ℃ 数据。三份资料涉及不同材料样本，密度等数值存在差异。仅按字段引用所列来源，80 ℃ 算例使用定值近似。高温、批次和寿命适用性均未验证。[Carpenter M50](https://www.carpentertechnology.com/hubfs/7407324/Material%20Saftey%20Data%20Sheets/M-50.pdf#page=1) · [NASA/TM 2015-218745](https://ntrs.nasa.gov/api/citations/20160001346/downloads/20160001346.pdf?attachment=true#page=21) · [Steels for Bearings，表 11](https://www.phase-trans.msm.cam.ac.uk/2011/Bearings/index.html)
- 新入口严格拒绝 `LEGACY_UNVERIFIED`、继承未知或部件不适配的材料记录。求解模板的材料模式、硬度、应变极限、磨损字段和内置寿命模型仍属于沿用的模型设定。来源核实仅覆盖写入的名义体物性。

### 润滑与 κ

κ 取工作温度运动黏度与参考运动黏度之比。参考运动黏度按 NSK 给出的 ISO 281:2007 公式以 rpm 和 mm 计算。转速低于 1000 rpm 时使用 `45000 × n⁻⁰·⁸³ × Dpw⁻⁰·⁵`，否则用 `4500 × n⁻⁰·⁵ × Dpw⁻⁰·⁵`。首版支持内圈转动、外圈固定。平均直径 `dm=(d+D)/2` 须显式选择，并随证据返回。工作运动黏度优先用明确的工作温度源值，或在目录两点覆盖的温度区间内沿用 C# 黏温插值。两种黏度输出均为 mm²/s。VG32 在 80 ℃ 得 8.800 mm²/s。6000 rpm 下，Dpw 74 mm 得参考黏度 6.753 mm²/s 和 κ=1.303，dm 80 mm 得 6.495 mm²/s 和 κ=1.355。[NSK 节圆公式](https://www.nsk.com/am-en/engineering/knowledge-base/reference-kinematic-viscosity/) · [Schaeffler 平均直径口径](https://www.schaeffler.com/remotemedien/media/_shared_media/08_media_library/01_publications/schaeffler_2/catalogue_1/downloads_6/hr1_de_en.pdf#page=43)

本算例保持架口袋和引导面选项均为 2，目录油品工作温度下的动力黏度写入 `rec 10.6.pocVis/gsVis`，单位 Pa·s。OUT 的滚道油模型为 MIL-L-7808。κ 用于润滑建议和诊断。RoBAS 的 LAMDA 保持自身的模型、观察球位和定义。

### 指标使用口径

| 证据 | 单位和聚合 | 本阶段用途 |
|---|---|---|
| 安装尺寸、环形包络体积 | mm、mm³，采用源代码舍入后的几何，体积扣除中心孔 | 可用于明确的几何工程约束与目标 |
| 总功耗、接触应力 | W 取 OUT 总量，MPa 分别取内外圈和全部球位峰值 | 显式授权的数值研究排序或门槛，保留模型和收敛限制 |
| 局部最高油膜温度 | 加载接触上的局部油膜温度最高值，原 K 转 ℃，保留球位和接触侧 | `MODEL_RESEARCH`。受给定固体温度和内置滚道油模型限制 |
| 整体稳态温度 | 整套轴承的热平衡温度，当前求解模式未求解 | `UNVERIFIED`。给定固体温度与局部油膜温度各有独立口径 |
| 工作游隙 | `Internal Clearance`，m，保留正负号，展示可换算 μm | `MODEL_RESEARCH`。受配合和给定热边界影响。初始 `freeIntCls`、`DIA PLAY` 回显和 C0 几何游隙分别记录 |
| LAMDA、搅油占比、旋滚比 | 无量纲。LAMDA 为最重载滚动体打印值。搅油取报告分数。旋滚比内外圈按绝对峰值选点并保留符号 | 诊断。保留滚道模型、开关、球位和来源 |
| 接触边缘深度、弦向距离 | m，在各侧加载接触上分别取最小值，保留符号 | 诊断。到挡边的工程安全裕度待验证 |
| 基本寿命、修正寿命 | h，按 Original LP、Current LP、GZ、IH 及基本、Tallian、STLE 分开，统一接口提供整套值，分部件见解析证据 | Current LP、GZ 的基本、Tallian 和 STLE 为 `MODEL_RESEARCH`。任务预先指定具体指标名。Original LP、IH 保留诊断用途。缺项、非有限及特殊哨兵均保留不可用状态 |

统一评价从已有 `parsed_results.json` 提取证据，不重新实现 OUT 解析。约束按工况记录三态，再按约束 ID 汇总。确认超限可短路，诊断可显式全算。异常退出、破损核心结果与物理超限分别记录。指定工况和按方向选最不利值可直接使用，时间加权当前只适用于拥有完整有效占比的功耗。仅在同一任务定义下对完整目标向量按资格求 Pareto。

全部规定工况完成、目标齐全、全部规定约束通过时，在声明的任务模型内归为 `FULLY_VERIFIED_FEASIBLE`。无额外约束的任务也能取得这项资格。存在未验证要求或未验证工况，但目标仍完整时，保留条件化资格。模型资格与 `engineering_feasibility`、`convergence_status` 和指标的 `limitation` 分别记录。研究约束的 `PASS` 只用于对应模型的研究任务。

## 独立审查后的接口修正

- `DesignTaskBrief` 用于构建正式工程优化问题，包络权限、工况和数学目标在此阶段需要明确。用户未指定的内部几何范围可以省略，由 `build_engineering_space()` 派生。PR-04 将实现初次需求理解时的未完成参数表达。
- 当前生效边界使用 `VariableSpec.lower/upper`，软限在授权前按该边界执行。可另用 `absolute_bounds` 声明硬限制。显式授权放宽须保留原合法区间，且新范围须在绝对边界内。原离散选项继续有效，软区间放宽本身不会增加离散选项。
- 构建和恢复时从任务书重新核对路线权限及两套设计域。恢复既有任务使用 `RouteOptimizationProblem.restore(saved_problem, task=authoritative_task)`，对照独立保存的任务书。粗采样和求解前再次核对构建时的任务书以及合法域和初始域，检查固定值、尺寸限值、离散选项和路线配置。
- `candidate_id` 包含路线 ID、实际配置及候选参数。相同方案在不同任务版本中保留候选身份，`evaluation_id` 随任务签名变化。约束三态和工程约束状态单独保留。已经得到实算证据、且目标不完整的候选在没有更优先的失败状态时标为 `OBJECTIVES_UNAVAILABLE`，从交付资格与 Pareto 中排除。
- 修正后重跑三条共同几何对照，各路线的 DATA 与 OUT 哈希仍和首轮验收一致。环形体积的变化只反映目标定义更新。

### 双盒范围的依据

用户锁定值、授权区间、授权离散值和绝对限值参与 Ω_hard。标为 `AGENT_DECIDED` 的几何区间及离散偏好进入 Ω_llm 的推荐阶段，只收窄 Ω_init。明确为该参数授予的绝对边界继续限制 Ω_hard。委托系统选择包络尺寸时，任务仍需提供对应包络的有限绝对边界。

对有效尺寸，源几何要求 `Dpw − 2fi·Dw > d`、`Dpw + 2fo·Dw < D`，且 `fi, fo > 0.5`。由此保守投影球径、节圆和曲率范围。保持架有效宽度必须小于 B。未舍入的保持架宽度至少为兜孔直径加 2.5 mm，合法兜孔大于球径。推导使用 B 的有效上界并保留半个宽度舍入步长。球径与节圆投影额外保留原始输入的半个步长。球数沿用几何及 DATA 的整数支持域 3–64。每个候选仍走完整沟道、挡边及保持架桥厚检查。初始游隙独立于 C0 几何。未指定或委托游隙时采用任务显式记录的 `clearance_study_bounds_um`，默认 0–5 μm 来自 PR-01 的两个实算输入端点。该范围是研究设定，中间值和域外行为仍需实算。

回归中，内径固定 50 mm，外径软上限由 100 mm 获准扩大至 112 mm。原合法点（D=100、Dw=18、Dpw=74 mm）仍可用。新开放点（D=112、Dw=27、Dpw=80 mm）通过源几何，且球径超过旧域。另一新点（D=112、Dw=8、Dpw=101 mm）通过源几何，且节圆超过旧域。扩大宽度后的新球径点、舍入前后双校核以及固定值和明确范围保留均有反例测试。

## 自审与回归

- 现有的几何内核、DATA 生成路径、进程执行、OUT 解析和缓存继续共用。旧入口只在自己的适配边界读取并校验 `confirmed`，新入口传入路线、候选及单个工况的定值。PR-01 的材料历史复算仍可从旧入口运行。
- 设计空间保留原始生效边界、固定值、离散球数和选择值。每个候选同时校验原始和有效舍入值，耦合检查共用原几何规则。推荐域作为交集或带记录的安全回退，有限次抽样失败只说明本批未找到合法采样点。
- 回归覆盖来源和权限、构建和恢复反例、授权放宽、原始与舍入几何、短路、三态、目标缺失、Pareto、诊断有效性、κ、严格材料和跨入口 DATA 一致性。新增寿命与功耗共同排序、缺失与哨兵寿命、模型内完全通过、工况和整体温度未验证，以及几何投影和授权边界回归。Windows 本地全量运行 `python -m pytest -q -m "not live"`，提供原版参考模板后 462 项通过，5 项真实 LLM 测试未选中。Ruff 和 Git diff 检查通过。
- 接口支持后续调用方独立传入候选并消费同一评价结果。本阶段仅提供固定种子粗采样和优选，Agent、LangGraph、Direct Search 算法及缓存身份逻辑均沿用当前代码。

## 复现与原始证据

[机器可读验收回执](pr02/engineering_acceptance.json)记录 EXE、参考模板、输入、输出与证据归档的 SHA-256。最新 Windows 全量结果保存在 `D:/RotorStudio/bearing_mvp_acceptance/pr02_contract_v1`。其中 `task.json`、`problem-*.json`、`samples-*.json`、`stage-all.json` 和 `short-circuit.json` 记录完整流程，`research-life-power.json`、`research-life-shortfall.json` 记录指定寿命研究重评。原始运行证据按 `runs/run-*` 保存，`representative_evidence.zip` 集中保存三条名义路线、旧基线、命中请求和两次 408 的原始输入输出、回执、日志和可用的解析结果。成功运行的进程日志可以为空。缓存命中请求引用原始运行的 OUT 和进程日志。归档在本机验收目录。

在项目根目录使用已有虚拟环境和 PR-01 资源执行下面的命令。每次选择新输出目录。

```powershell
$root = 'D:/RotorStudio'
$runs = Join-Path $root 'bearing_mvp_acceptance'
$exe = Join-Path $root 'ui_rotorstudio-9857bcc7afce658be15dfd2b559a55cb12b55bbd/NetLib/RoBAS_Resources'
$reference = Join-Path $root 'robas_dgb_validation/runs/agent_only_acceptance/final/reference43.txt'
$baseline = Join-Path $runs 'pr01_review_8e28691e/run-5d5231103a52422187764dbaf6bbba11'
$sourced = Join-Path $runs 'pr01_sourced_1797151273681/sourced_research'
$out = Join-Path $runs ('pr02_replay_' + [guid]::NewGuid().ToString('N'))
.\.venv\Scripts\python.exe -B examples/pr02_engineering_acceptance.py `
  --resources $exe --reference-data $reference --legacy-baseline $baseline `
  --legacy-sourced $sourced --out $out
$env:ROBAS_DGB_REFERENCE_DATA = $reference
.\.venv\Scripts\python.exe -m pytest -q -m 'not live'
.\.venv\Scripts\python.exe -m ruff check .
git diff --check
```
