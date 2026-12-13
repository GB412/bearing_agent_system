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

目录油品的工作温度动力黏度只更新模板启用的保持架兜孔和引导界面 `pocVis` 与 `gsVis`。两组对照在 OUT 中均打印 MIL-L-7808 滚道模型。随油品改变的功耗只能在这个混合设置内解释，不能据此称滚道的牵引、膜厚、热输出均适用于目录油品。准静态模式使用给定套圈温度，接触油膜温度与轴承整体稳态温度分别处理。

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

每次使用尚不存在的输出目录。完整运行通过。12 个 CLI 请求含 11 次真实 EXE 调用，其中 9 次退出 0、2 次退出 408。其余一次为独立进程提交的同输入缓存命中。

| 对照 | 真实观察 |
|---|---|
| 旧基准 | DATA 与 OUT 完全一致。23.23 W，内圈/外圈 779.9/591.1 MPa。 |
| 仅改变载荷、内圈转速或节圆，同基准分别比较 | 5500 N 时内圈 796.3 MPa。6600 rpm 时 27.71 W。节圆 76 mm 时 24.52 W。各自使用不同的有效输入和缓存键。 |
| 工作游隙核查 | 基准 DIA PLAY 为 0。原始配合 10/50 μm，OUT 工作配合 143.1/−12.21 μm，工作游隙 `−1.123E−04 m`，即 −112.3 μm。给定室温 298.15 K、固体 353.15 K。单独输入游隙 5 μm，工作游隙变为 −107.3 μm。外圈输入配合归零时变为 −104.6 μm；内圈归零时 OUT 工作内圈配合为 −62.21 μm，工作游隙在打印精度下保持 −112.3 μm。上述核对证实字段和单位，未反推 EXE 内部接触或热配合公式，也未改动基准。 |
| VG32 → VG46 | 两个保持架界面黏度从约 0.00718 增至 0.00949 Pa·s。功耗由 23.23 增至 28.82 W，滚道模型仍显示 MIL-L-7808。 |
| 套圈和球使用 100Cr6-IBC | 正式入口实算退出 0，功耗 86.20 W，内圈峰值 2229 MPa，工作游隙 −55.38 μm。该对照说明物性进入求解并显著影响结果。未用这些数字声称精度、物性校准完成或方案合格。 |
| 缓存 | 同一 DATA 再次提交时返回 HIT，指向原始回执，不产生新的进程日志。单工况输入或求解器身份变化的缓存失效另有覆盖。 |
| 非零退出 | 同基准设置初始游隙 25 μm，两次均为 MISS 并分别退出 408。部分 OUT、DATA、求解回执及含 HG1S 越界的进程日志保留，两个请求均无可用指标。 |

本机证据目录为 `D:/RotorStudio/bearing_mvp_acceptance/pr01_1797149018188`，`acceptance.json` 逐项记录命令、退出状态、EXE 哈希、缓存和文件路径。基准旧审查目录及提交均保留。授权本地资源、原始大体积产物及 EXE 通过本机路径提供。

## 软件回归与自审

Windows 本机设置 `ROBAS_DGB_REFERENCE_DATA` 为上述模板后，运行 `python -B -m pytest -p no:cacheprovider -m 'not live' -q`，432 项通过，5 项付费 API 测试未执行，17 条依赖弃用提示。`ruff check --no-cache .` 与 `git diff --check` 通过。自动化夹具用于验证模板映射、解析和损坏缓存等分支，真实 EXE 证据见上表。

自审核对了输入字段、单位、原始文件哈希与 408 分支。消除了原有材料写入两份循环及寿命哨兵的重复处理。现有几何、搜索和流程入口均予复用。可由后续阶段调用当前单工况接口；候选资格、多工况目标聚合、优化与 Agent 调度属于后续 PR。本报告交由用户验收。
