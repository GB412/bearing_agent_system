# DGB V3 阶段一验收

基线为 `codex/mas-web-workbench` 的 `95d78ed6a0fa80ac63ae74114576704e0d31893a`，包含 PR‑07 的 `423d794`。开工前本地和 GitHub 一致，工作区干净，基线 592 项离线通过。阶段一在 `codex/dgb-engineering-guided-search-v2` 独立开发。

## 修改与边界

- `requirement_agent.py` 在有可核验原话依据的首次关键锁定写入失败时复用待澄清状态。回执列出字段及原因。正确写入或明确撤回后才解除阻塞，未核实的模型提议不能替用户新增锁定。
- `requirement_models.py` 支持在现有文本偏好上携带最小的结构化目标意图。`bearing_design_task.py` 对照原偏好、指标、方向和用途。支持旧需求文本明确给出的常见方向。寿命阈值保持硬约束，受支持的寿命输出模型在任务中显式声明。
- `dgb_geometry.py` 在共享内核用已舍入沟底直径拒绝零或负径向壁厚，保留原 `RACEWAY_BREACH` 错误码优先级。`physical_metrics.py` 输出内外圈壁厚及其对 `H=(D−d)/2` 的比值。该证据只用于几何检查。
- `engineering_evaluation.py` 统一选择真实 Pareto 端点和双目标折中点。总控、粗筛和 Web 复用结构化候选资料。`optimization_engine.py` 保留 `improved` 的向量变化语义，另记同资格层的极值与改善、首次模型内达标。三个可比有效阶段的极值变化低于 1% 只提供提示。
- CLI 和 Web 共享 20 个粗筛样本、200 次粗筛提议、200 次单阶段提议、20 次单阶段评价、入口默认 1 次诊断试算。底层默认仍为 0。正式搜索从 `seed + 10007` 初始化，同一设计问题续跑仍使用原随机状态。已有 50 轮保护和每次最多 2 个诊断试算继续生效。累计评价、EXE 和缓存仅作统计。
- 工作台合并连续同路线、同问题的搜索，保存原始事件。页面单列需求阻塞、粗筛、搜索、模型内达标和前沿数量。单目标按有效目标排序，多目标继续使用后端前沿，实际极值和收敛状态从计算证据显示。

装球角、经验研究阈值、配合及游隙物理验证、持续推荐域采样和诊断策略实验留在相应阶段。现有四 Agent、LangGraph、优化接口和物理求解器均沿用。复杂语言偏好仍依靠需求 Agent 的结构化理解，当前校验不覆盖任意自然语言表达。

## 离线回归

```powershell
$env:ROBAS_DGB_REFERENCE_DATA = 'D:/RotorStudio/robas_dgb_validation/runs/agent_only_acceptance/final/reference43.txt'
.\.venv\Scripts\python.exe -m pytest -q -m 'not live'
.\.venv\Scripts\python.exe -m ruff check .
node --check src/bearing_agent_system/web/app.js
git diff --check
```

602 项通过，5 项在线用例未选中。Ruff、JavaScript 语法和 Git diff 检查通过。针对性回归覆盖 M50 首次写入失败、正确补录和明确撤回，与真实用户原话不符的提议，功耗/体积目标与寿命约束分离，定性和否定偏好，多工况聚合，源舍入零壁厚、阻止旧零壁厚候选导入与求解，前四个之后的目标端点，以及零值、负值、MAX、无极值变化但前沿变化。

## 历史重判与真实求解

三份历史 `result.json` 均可读取，相关目录分别保存 609、249 和 6,544 份原始求解报告。核对了 DATA、OUT 和原始轨迹，验收后记录的三个 `result.json` SHA‑256 与验收前一致。

| 历史案例 | 只读重判范围 | 因正壁厚拒绝 | 真实复算 |
|---|---|---:|---|
| 风机 Web `mas-3cde562fd4b8` | 已保存的 609 个候选，原前沿 18/18 通过正壁厚 | 2 | 1 次 EXE，45.55 W。受控编译使用功耗最小和环形包络体积最小，300 h 作为寿命约束 |
| 高温 M50 Web `mas-9ce95974da20` | 已保存的 153 个候选，原前沿 1/1 通过正壁厚 | 0 | 巡航和重载共 2 次 EXE，加权功耗 27.802 W。受控补录后内外圈均为 `USER_FIXED` 且只能选 M50 |
| 风机大额度 `mas-712f6b007870` | 文件中的 59 个原前沿候选，均通过正壁厚 | 0 | 1 次 EXE，19.79 W |

四次复算的 DATA 和 OUT 均与选取的原始算例逐文件 SHA‑256 一致，核心输出有效，收敛保持 `UNKNOWN`。历史重判只复核新几何必要条件，表格中的前沿数量不是重新优化后的新前沿。受控编译使用保存的需求和明确构造的提议，未发起新的真实模型调用。

物理回执、完整路径和历史文件哈希位于 `D:/RotorStudio/bearing_mvp_acceptance/dgb_v3_stage1/engineering-75fb953f/acceptance.json`。同目录为各次新计算的 `evaluation.json`、DATA、OUT、解析及求解记录。

## 浏览器验证

- 使用受控离线模型响应在实际网页提交 M50 要求。首次失败时开始按钮禁用，显示两项待确认材料；补录后两套圈均固定为 M50，开始按钮恢复可用。该交互没有启动物理计算。
- 导入真实历史风机和高温任务。风机 208 条原始事件显示为 8 张卡片，连续 50 个同问题搜索阶段可展开。高温 58 条原始事件显示为 10 张卡片。单目标表显示 55 个有效达标候选，实际最优在首位。
- 屏幕截图和 JSON 回执位于 `D:/RotorStudio/bearing_mvp_acceptance/dgb_v3_stage1/web-f16442f6`。旧历史报告缺少某项新统计时，页面保留缺失状态。

本阶段没有验证新的真实 DeepSeek 自主协作轨迹，也没有宣称装配或套圈强度已经验证。阶段二从独立工程验证开始，等本阶段验收后再开展。
