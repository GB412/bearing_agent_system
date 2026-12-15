# DGB 需求语义交接验收

2026-12-15 · 基线 `e7065bb` · `codex/dgb-engineering-guided-search-v2`

## 问题与改动

- 历史高速工业电机 `mas-ec365574278c` 的原话明确采用油润滑，但需求书没有润滑方式，时间线记录了写入失败。历史高温传动轴 `mas-9ce95974da20` 同样丢失了两套圈的材料限制。读取了原始记录，保存内容和物理证据保持原样。历史文件保存了拒绝事件，无法核查当时未记录的原始提取 JSON。
- 需求写入和首次失败阻塞使用了两套字面匹配，设计编译另有独立的润滑方式列表。现由两阶段共同解释润滑方式、现有材料别名和 VG 标号。`UserSource` 仍留存原话。M50 通用牌号保持为用户牌号，设计侧再映射到严格目录的名义研究物性。宽泛材料类别继续走部件适用性和权限校验。油润滑与油品牌号分别记录。
- 配合的原始单位和符号由现有数值读取逻辑核查。`0.02 mm` 和 `20 μm` 可表达同一限制，设计侧从相应需求字段的真实原话核对引用和换算。公差带代号、含糊数量和不支持的输入仍需处理后才能编译。
- 离散提议具有真实引用仍可能与授权不符。明确询问和非绑定偏好不视为锁定，显式排除且无可用结构表达时进入既有澄清状态。对明确撤回，仍核验本轮原话、对应待澄清字段和实际写入。无法核实的来源、未经授权解除锁定和错误换算均被拒绝。上下文仍可帮助理解，历史片段本身不能赋予修改权限。
- 优化目标优先消费类型化偏好和真实来源。等义目标、方向及聚合相同时合并为一项并保留各来源。寿命门槛、紧凑性、否定偏好及明确目标方向继续接受编译检查。旧需求仍可使用原来的有限目标解释。
- 检查了总控、诊断、优化以及 CLI/Web 的交接。现有界面已消费 `rejected`、`blockers` 和就绪状态，需求侧增加中文字段回执即可。任务及路线身份、用户硬边界、几何、计算证据和求解器检查沿用现有实现。

## 真实 DeepSeek 验收

模型由入口配置，本次用 `deepseek-flash`。三批合计 19 次调用，108,051 Token。原始输入、响应、结构化需求、编译任务和路线均保存在本机验收目录。首批路线用已保存的实际模型响应重新通过 `build_route_problem()` 校验，定向复验脚本直接执行该校验。本轮执行到工程问题构建，没有运行新的 RoBAS 候选或优化阶段。

| 案例 | 实际结果 | 调用 / Token |
|---|---|---:|
| 高速工业电机，短版 | `oil / USER_FIXED`，功耗最小化，寿命下限 500 h，三条合法路线 | 2 / 11,825 |
| 高温传动轴，M50 | 两套圈 `USER_FIXED`，两条路线均用 M50 名义物性，油品和球材仍可选 | 2 / 13,040 |
| 配合、委托与节能偏好 | `0.02 mm → 20 μm`，保持球材、油品委托，三条路线均保留配合要求，唯一目标为功耗最小化 | 2 / 13,213 |
| 询问、排除、撤回，首轮 | 询问未锁定。排除被模型写成未定义的 `USER_EXCLUDED`，旧拒绝路径错误放行。本次记录保留 | 4 / 21,286 |
| 高速工业电机，历史原始输入 | `oil / USER_FIXED`，保留 500 h、2,500 MPa、300 W 三个门槛，唯一目标为功耗最小化，三条合法路线。未额外增加体积目标，原文最后指定一个目标 | 2 / 15,279 |
| 询问、排除、撤回，第一次定向复验 | 排除成功阻塞。模型将明确撤回标为一般解决，流程仍等待，记录保留 | 3 / 12,467 |
| 询问、排除、撤回，最终定向复验 | 三轮就绪状态为 `true → false → true`。询问未锁定，排除阻塞，撤回后球材委托、油润滑锁定，三条路线通过工程问题构建 | 4 / 20,941 |

模型在电机和交互案例中偶尔把已经正确解析的定值参考温度又提议写入委托字段。冗余写入被拒绝，真正的 `requested_reference_temperature_c` 保留 70 °C，并用于编译。还有一次模型尝试将“润滑方式目前还没定”锁定为固定值，程序拒绝该提议。复杂授权语义仍由模型理解。系统能核查来源及明确冲突，开放式对话仍可能需要澄清。当前排除要求在无法用明确备选集合表达时，需补充允许范围或由用户明确撤回。求解支持的润滑方式仍为油润滑，其他方式的真实要求会保留并报告模型限制。

三批原始证据位于 `D:/RotorStudio/bearing_mvp_acceptance/semantic_handoff_20261215`、`semantic_handoff_recheck_20261215`、`semantic_handoff_withdrawal_20261215`。首批与复验目录各自保留，真实失败未被覆盖。历史对应的 `result.json` 仅作只读对照。

## 回归与复现

基线 602 项离线通过。最终 625 项离线通过，5 项真实测试标记被排除并由独立验收记录区分。Ruff 和 Git diff 检查通过。本轮覆盖原文和标准值等价、真实但不相关的来源、否定、委托及撤回、单位与符号、未生效初次锁定、用户限制不降级、多工况目标和跨模块路线交接。

```powershell
$env:ROBAS_DGB_REFERENCE_DATA = 'D:/RotorStudio/robas_dgb_validation/runs/agent_only_acceptance/final/reference43.txt'
.\.venv\Scripts\python.exe -m pytest -q -m 'not live'
.\.venv\Scripts\python.exe -m ruff check
git diff --check
```

使用本机目录文件运行真实测试。未配置环境变量时，脚本会以隐藏输入方式读取密钥。输出目录须为新目录。

```powershell
$oilCatalog = 'D:/RotorStudio/ui_rotorstudio-9857bcc7afce658be15dfd2b559a55cb12b55bbd/NetLib/RoBAS_Resources/Resource/lubricantDB.csv'
.\.venv\Scripts\python.exe -m examples.semantic_handoff_acceptance --oil-catalog $oilCatalog --out 'D:/RotorStudio/bearing_mvp_acceptance/semantic_handoff_manual'
```

## 本机复测补记

用户工作台任务 `mas-61778deb64d9` 记录了 `oil / USER_FIXED`，但其工况没有所要求的 70 °C。时间线只有委托字段 `reference_temperature` 的拒绝回执，未记录定量参考温度写入，原来的拒绝路径没有阻塞就绪。当时尚未执行优化或物理求解。

固定参考温度误送到委托字段时，仅在可核实的明确套圈或固体参考温度原话下转换到 `requested_reference_temperature_c`，再走已有数值与单位校验。错误换算会阻塞。环境温度和咨询不触发这条转换。对应的真实复测保存为 `D:/RotorStudio/bearing_mvp_acceptance/semantic_handoff_temperature_fix_20261215/motor-oil.json`。需求写入及工况编译已核实为 `70 °C / USER_FIXED / PRESCRIBED_SOLID`。该次设计方案另外因重复功耗偏好未正确绑定而被目标校验拒绝，未启动求解。
