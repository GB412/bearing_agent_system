# PR-01 DGB 单工况物理求解与验收

本报告对应 V2 改造的物理求解阶段。比较基准为集成分支提交 `135e44de16b315721300c78d9e319d719926f498`。继续使用已有 `robas_solve` 入口、几何模型和原版 Windows x86 RoBAS 8.11。现有对话和 Direct Search 沿用原有调用方式。

## 输入、输出与使用方式

- `--brief` 模式可传 `--free-clearance-um`、`--outer-fit-um` 和 `--inner-fit-um`，Python 对应 `DGBProfile` 的同名字段。输入单位为 μm，DATA 接收 m。RoBAS 把 `rec 5A.freeIntCls` 回显为 **DIA PLAY**，其意义与 C0 沟道几何计算的游隙不同。外圈、内圈分别写入 `rec 9.0.raceFit1/2`。显式输入的正负值原样换算，验收案例覆盖零值和正值，未确定所有材料、尺寸、配合符号下的求解适用范围。
- 省略参数时沿用历史配置。游隙为 0，配合继承模板。输出清单记载实际生效值及其来源。载荷惯例为径向 +Z、轴向 +X。原始 DATA 回放采用文件中的数值。
- `evaluation.json` 分开记录 `process_status`、`output_validity`、`convergence_status` 和 `engineering_feasibility`。核心通过项为逐球接触载荷和应力、总功耗、工作游隙。退出 0 且核心可解析只说明具备数值证据。收敛为 `UNKNOWN`，工程可行性为 `UNASSESSED`。部分 OUT 不改变非零退出的执行结论。
- `parsed_results.json` 额外给出搅油功耗比例、最重载滚动体的三列 LAMDA 及报告中的滚道油品模型。LAMDA 无量纲，对应 STLE 部分的外圈、内圈和滚动体列。逐球油膜厚度、油膜温度和刚度仍按原各自表格的单位和适用条件读取。IH 寿命表中打印为 `9.999E+99` 的格保留原 token、标记 `IH_LIMIT_SPECIAL` 并置空数值。
- `--cache-dir` 启用可选的本地缓存。键由最终 DATA 字节与已核验 EXE 的 SHA-256 构成。材料、油品的有效数值及本模式配置均已写入 DATA。缓存索引引用原算例目录，命中前重新核对原始文件并解析。命中请求目录有本次输入和回执，`run_directory` 指向原始 DATA、OUT 和进程日志。时限只影响调用控制。失败、缺失和损坏的证据均不产生有效命中。并发同键允许重复实算，成功索引用原子替换发布。

## 物性依据和模型适用范围

实验材料 ID `material:100Cr6-IBC` 仅用于明确选择该记录的内外圈和滚动体。它使用 IBC 对细晶、真空脱气 100Cr6 轴承钢给出的名义物性，即密度 7830 kg/m³、弹性模量 208 GPa、泊松比 0.3、线膨胀 12×10⁻⁶/K、比热 470 J/(kg·K)、导热系数 46 W/(m·K)。资料没有给出这些数值的完整温变曲线。此条目支持受控对照，具体零件的材料、热处理、温度范围及寿命适用性仍需独立验证。[IBC TI-I-5010.3 §6.1，第 70 页](https://www.ibc-waelzlager.com/images/PDF/Kataloge/EN/05_IBC%20Prec.%20Roll.%20Bear.%20for%20Ball%20Screws_TI-I-5010.3.pdf#page=71)

现有 CSV 条目标为 `LEGACY_UNVERIFIED`。其中“高碳铬轴承钢”的 52 GPa 和 7340 kg/m³ 与默认表锡基合金行相同，“氮化硅”的 71 GPa 和 2770 kg/m³ 与默认表铝合金行相同。保留原始行供追溯和回归。当前实算新材料案例仍保留旧保持架材料、轴与壳体设置和模板的疲劳模型参数，因此该案例也不代表整套轴承已校准。

**有出处的载荷算例。** 现用表中“中碳合金钢碳”的六项物性与默认表的“钛合金”完全相同。轴、壳体在参考模板中共用 C# `Material` 构造函数的默认值。历史配置保留作回归。在单独的研究算例中，内外圈和钢球选 `material:100Cr6-IBC`，保持架、轴和壳体显式选 `material:C45-OVAKO`。C45 采用厂家典型值，密度 7800 kg/m³、弹性模量 210 GPa、泊松比 0.3、20–300 ℃ 平均线膨胀系数 12×10⁻⁶/K。比热 470 J/(kg·K) 与室温导热系数 42.5 W/(m·K) 为厂家范围的中点，分别对应 460–480 和 40–45。这是研究算例的明确选材，实际齿轮箱牌号仍须查图纸。 [Ovako C45 物性表](https://steelnavigator.ovako.com/steel-grades/c45/pdf?variantIDs=136#page=2)

**正式设计的材料准入。** 结构化计算的 `--require-sourced-materials`（Python 为 `DGBProfile(require_sourced_materials=True)`）在生成最终 DATA、查询缓存及启动 EXE 之前检查所有部件，拒绝 `LEGACY_UNVERIFIED` 及 `INHERITED_UNVERIFIED`。轴和壳体分别通过 `--shaft-material-id` 和 `--housing-material-id` 显式传入。上述研究配置的六个部件均通过名义物性来源检查，清单标明 `bulk_properties_only`。模板继承的磨损、硬度、疲劳参数及实际服役适用性仍未核定。未来正式寻优须默认启用此检查并核对工况适用性。历史 CLI、原始 DATA 重放和现有 Direct Search 可用于原样回归。未核定来源的结构化输入标为 `REGRESSION_OR_EXPLORATION_ONLY`，其排名仅供对照。

目录油品在规定工作温度下换算出的动力黏度（Pa·s）仅在对应界面的选项为 2 时写入 `rec 10.6` 的 `pocVis`（保持架兜孔）和 `gsVis`（保持架—套圈引导面）。基准 OUT 第 178–179 行分别打印 Cage Pocket 和 Cage/Race Land。目录派生的密度、比热等只记录，未覆盖滚道油模型或换热配置。VG32、VG46 两组均打印 `MIL-L-7808`。当前只能比较目录黏度输入对上述界面和同一混合配置总功耗的影响。滚道牵引、膜厚、接触温度及寿命修正对所选目录油品的适用性待验证。准静态给定套圈温度不能替代整体稳态温度预测。

## 游隙字段的实际口径

| 字段 | 定义、单位与映射 | 当前证据边界 |
|---|---|---|
| `freeIntCls` | 求解器的初始内部游隙输入。C# 的 `FreeIntCls` 属性以 mm 表示，底层字段以 m 写入 `rec 5A`。当前 CLI 以 μm 输入并除以 10⁶。 | 已核对实际写入和回显。负值的全部含义、可用范围及与测量游隙的精确换算未核定。 |
| `DIA PLAY` | OUT 几何区给上述输入的直径方向游隙回显，单位 m。基准为 0，输入 5 μm 时回显 `5.00000E−06 m`，未观察到倍数转换。 | 回显只确认这个输入在该配置下的口径。 |
| `geometry_clearance_mm` | 现有 C0 表按轴承孔径取区间中点。在 d = 50 mm 时为 0.017 mm。该数值仅进入名义几何派生，外圈沟径为节圆加球径再加此量，并继而计算挡边。 | 它与 RoBAS 的 `freeIntCls` 分开。显式更改后者时，几何游隙及几何派生未变。 |
| `Internal Clearance` | OUT 的 Applied Parameters 区输出，单位 m，结构化保留原数值。报告值对应当前配合、给定温度及工况。基准为 −112.3 μm，单独输入 `freeIntCls = 5 μm` 后为 −107.3 μm。 | 内部装配、热状态、变形所用方程，以及能否与设计规范的径向游隙或预紧量直接换算，仍待验证。负值保留为计算观察。 |

源头可对照本机 RoBAS 的 `Core/BallBearing/BallBearingGeometry.cs:117`、`BallBearingAnalysis.cs:100,498-500`，以及本项目 [几何实现](../src/bearing_agent_system/dgb_geometry.py)。

## 指标可用于什么判断

下列指标已对照基准 OUT 的原始字段。当前可输出诊断证据或在同模型、同物性及同工况下做探索对照。正式优化目标或硬约束须另行确认物理定义、适用范围和工程阈值。缺失、无效及哨兵格不可拿来补默认值或作为达标证据。

| 指标 | 提取口径与单位 | 当前可否直接用作正式目标或硬约束 |
|---|---|---|
| LAMDA | OUT 第 589 行，STLE 段按外圈、内圈、滚动体的顺序报告最重载滚动体的无量纲值，分别为 2.150、1.590、2.150。 | 暂不可。未证实等于全体接触的最小膜厚比。受滚道实际油模型限制。 |
| Current LP 与 GZ 寿命 | 逐模型、逐部件保存。基本寿命 `basic_life` 及 Tallian、STLE 修正寿命 `modified_life` 均为 h；`life_factors` 无量纲。基准整套基本寿命分别为 2.123×10⁷ h 和 4.992×10⁷ h。 | 暂不可。可同模型对照。正式使用前应明确模型、部件、修正方式、材料及疲劳常数的适用性，并独立校核工况。不能从候选的多个模型中挑数值最大的当达标。 |
| 最高油膜温度 | 原表 `Lub Film Temp` 为 K，`film_temperature` 按 K − 273.15 转成 °C，按球和滚道保存。基准已报告接触中的最高值为第 1 球内滚道 353.3 K，即 80.15 °C。 | 暂不可。可比较明确负载接触的有效报告值。须事先定义接触集合和数据完整性，且此量不能代理轴承整体稳态温度。 |
| 挡边距离 | `outer_contact_edge_depth` 是原表 `Outer Contact Edge Depth from Shoulder`，两列按外圈、内圈归档，单位 m。基准第 1 球为 0.003196 / 0.003067 m。紧接着的 `inner_contact_edge_chord` 是另一组弦向距离，保留原符号。 | 暂不可。还需要验证符号和接触截断的临界关系，以及加工公差下的允许值。只报告原始距离或用于几何诊断。 |

GZ/LP 的公式背景见 [Gupta 与 Zaretsky 的论文](https://www.pradeepkguptainc.com/Documents/Papers/GuptaZaretsky_2018.pdf)。这里的验收仅判断 EXE 报告中表、列和单位的提取是否准确。

## 真实 Windows 验收

入口为 `examples/pr01_robas_acceptance.py`，使用本机项目虚拟环境，提供原版资源、43 行参考模板、旧齿轮箱基准完整算例以及新的输出目录。基准参数为 50×110×27 mm、Dw 22.5 mm、6 球、Dpw 74 mm、fi 和 fo 均为 0.52。内外圈 6000/0 rpm，径向和轴向 5000/1000 N，固体给定温度 80 ℃。基准结果的 DATA 与 OUT 均按 SHA-256 与旧记录对比。

```powershell
Set-Location 'D:/RotorStudio/bearing_agent_system'
$baseline = 'D:/RotorStudio/bearing_mvp_acceptance/pr01_review_8e28691e/run-5d5231103a52422187764dbaf6bbba11'
$resources = 'D:/RotorStudio/ui_rotorstudio-9857bcc7afce658be15dfd2b559a55cb12b55bbd/NetLib/RoBAS_Resources'
$reference = 'D:/RotorStudio/robas_dgb_validation/runs/agent_only_acceptance/final/reference43.txt'
& ./.venv/Scripts/python.exe -B examples/pr01_robas_acceptance.py `
  --baseline $baseline --resources $resources --reference-data $reference `
  --out 'D:/RotorStudio/bearing_mvp_acceptance/pr01_replay_new'
```

每次使用尚不存在的输出目录。最终复算覆盖 14 个 CLI 请求，含 12 次真实 EXE 调用，其中 10 次退出 0、2 次退出 408。其余两次分别为独立进程命中缓存，以及在预热缓存存在时仍拒绝未核定材料的准入请求。

| 对照 | 真实观察 |
|---|---|
| 旧基准 | DATA 与 OUT 完全一致。23.23 W，内圈/外圈 779.9/591.1 MPa。 |
| 仅改变载荷、内圈转速或节圆，同基准分别比较 | 5500 N 时内圈 796.3 MPa。6600 rpm 时 27.71 W。节圆 76 mm 时 24.52 W。各自使用不同的有效输入和缓存键。 |
| 工作游隙核查 | 基准 DIA PLAY 为 0。原始配合 10/50 μm，OUT 工作配合 143.1/−12.21 μm，工作游隙 `−1.123E−04 m`，即 −112.3 μm。给定室温 298.15 K、固体 353.15 K。单独输入游隙 5 μm，工作游隙变为 −107.3 μm。外圈输入配合归零时变为 −104.6 μm；内圈归零时 OUT 工作内圈配合为 −62.21 μm，工作游隙在打印精度下保持 −112.3 μm。上述核对证实字段和单位，未反推 EXE 内部接触或热配合公式，也未改动基准。 |
| VG32 → VG46 | 两个保持架界面黏度从约 0.00718 增至 0.00949 Pa·s。功耗由 23.23 增至 28.82 W，滚道模型仍显示 MIL-L-7808。 |
| 套圈和球使用 100Cr6-IBC | 正式入口实算退出 0，功耗 86.20 W，内圈峰值 2229 MPa，工作游隙 −55.38 μm。该对照说明物性进入求解并显著影响结果。未用这些数字声称精度、物性校准完成或方案合格。 |
| 研究算例六个部件的名义物性均有来源 | 用同样几何、温度和载荷，对套圈及球使用 100Cr6-IBC，对保持架、轴和壳体使用 C45-OVAKO。严格准入通过，OUT 回显前三个部件为 7830 kg/m³，后三个为 7800 kg/m³。EXE 退出 0，功耗 83.58 W，内圈/外圈峰值应力 2213 / 1676 MPa，工作游隙 −53.53 μm。收敛仍为 UNKNOWN，工程状态为 UNASSESSED。 |
| 缓存 | 同一 DATA 再次提交时返回 HIT，指向原始回执，不产生新的进程日志。单工况输入或求解器身份变化的缓存失效另有覆盖。 |
| 非零退出 | 同基准设置初始游隙 25 μm，两次均为 MISS 并分别退出 408。部分 OUT、DATA、求解回执及含 HG1S 越界的进程日志保留，两个请求均无可用指标。 |

最终本机证据目录为 `D:/RotorStudio/bearing_mvp_acceptance/pr01_sourced_1797151273681`，`acceptance.json` 逐项记录命令、退出状态、EXE 哈希、缓存和文件路径。此前的收尾实算与基准审查目录仍可用于对照。

## 软件回归与自审

Windows 本机设置 `ROBAS_DGB_REFERENCE_DATA` 为上述模板后，运行 `python -B -m pytest -p no:cacheprovider -m 'not live' -q`，434 项通过，5 项付费 API 测试未执行，17 条依赖弃用提示。`ruff check --no-cache .` 与 `git diff --check` 通过。自动化夹具用于验证模板映射、解析、材料准入和损坏缓存等分支，真实 EXE 证据见上表。

自审核对了输入字段、单位、原始文件哈希与 408 分支。消除了原有材料写入两份循环及寿命哨兵的重复处理。现有几何、搜索和流程入口均予复用。可由后续阶段调用当前单工况接口；候选资格、多工况目标聚合、优化与 Agent 调度属于后续 PR。本报告交由用户验收。
