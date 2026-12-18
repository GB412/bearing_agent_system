# PR-02 单列深沟球轴承沟底壁厚核查

本次沿用 `robas-dgb-c0-source-v2`。壁厚属于几何派生指标，套圈强度未独立验证。未引入最小壁厚比例、评分或新的优化目标。

## 定义和证据

计算使用 [dgb_geometry.py](../src/bearing_agent_system/dgb_geometry.py) 的有效尺寸，单位均为 mm。C# 核查对象为 RotorStudio 快照 `9857bcc7afce658be15dfd2b559a55cb12b55bbd` 下 RoBAS 的标量套圈构造路径。

| 项目 | 当前计算与来源 |
|---|---|
| 基础尺寸 | d、D、B、Dpw 保留两位，Dw 保留三位。参见 BaseInnerRace、BaseOuterRace 和 BallRoller 的属性读取规则。 |
| 内沟底直径 | dgi = round₂(Dpw − Dw)，见 SingleRowDeepGrooveInnerRace.cs 第 53–56、97 行。 |
| 外沟底直径 | dgo = round₂(Dpw + Dw + Gr)，见 SingleRowDeepGrooveOuterRace.cs 第 57–60、102–103 行。 |
| Gr | 几何用 C0 值。默认按有效内径分段，以 μm 整数取中值再换算为 mm，见 DGBOptimizer.cs 第 566–604 行。显式几何覆盖值优先。不得用工作游隙或 DATA 的 freeIntCls 替换。 |
| 壁厚 | ti = (dgi − d) / 2，to = (D − dgo) / 2。径向截面高度 H = (D − d) / 2。相对壁厚 ti/H、to/H 保存为无量纲值，前端按百分数展示。 |

[physical_metrics.py](../src/bearing_agent_system/physical_metrics.py) 的四个指标已进入候选工况记录。几何内核先检查舍入后的 dgi > d、dgo < D，再检查沟肩和沟道曲率等条件。零、负壁厚优先报 `NONPOSITIVE_GROOVE_WALL`。正值只满足这一条几何要求。

## 与求解输入的对应关系

`DATA.txt` 的 rec 4 记录 d、D，rec 5A 记录 Dw、Dpw 和外、内沟肩直径（单位 m）。两个沟底直径由几何内核推导，DATA 没有独立的沟底直径字段。新增的输入清单字段 `inner_groove_diameter_mm` 和 `outer_groove_diameter_mm` 保留推导值，便于区分沟肩和沟底。OUT 输入回显只能核对实际写入的量。

例如历史候选 e80051e 的 Dpw = 119.10、Dw = 36.392、Gr = 0.024。dgi = 82.71，dgo = 155.52。rec 5A 中的外、内沟肩直径换算后分别为 140.96 和 97.27。

## 离线回归

历史任务 `mas-6e638dd77024` 共 201 个候选。4 个 Z > 40 的候选由 PR-01 拦截。其余 197 个均通过几何回归，重建的 DATA 与存档逐字节一致，rec 4 和 rec 5A 的上述六个尺寸与 OUT 的打印精度相符，788 个壁厚及相对壁厚读数均与存档一致。包含求解失败但具备有效输入几何的候选。未重新运行 EXE。

| 候选 ID 前缀 | ti (mm) | to (mm) |
|---|---:|---:|
| e80051e | 1.355 | 1.450 |
| fab98ae | 0.340 | 1.125 |
| 22a32e0 | 1.805 | 0.100 |

以 e80051e 为基准，分别只改 d 至 82.71、82.72，或只改 D 至 155.52、155.51，覆盖内外圈零、负壁厚，四个构造对照均被拒绝。上述三个正壁厚原始点均保留。

## 舍入边界

当前内核在毫米数值上乘以 100 取最近偶数再除以 100。旧 C# GrooveDiameter 属性先将 mm 转为 m 存储，读取时转回 mm 再 Math.Round。197 个点中有一个外沟底在二进制浮点半刻度上存在差异。a5c9993 的 127.425 mm 在现行内核为 127.42 mm，模拟 C# 单位往返为 127.43 mm，外圈壁厚相差 0.005 mm。该点历史计算异常。现行沟肩 122.38 mm 与历史 DATA 一致。为保持已使用的求解几何和评价口径，本次保留现行舍入路径，不混用两套结果。
