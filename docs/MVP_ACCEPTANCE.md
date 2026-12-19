> 历史复验文档。请在提交 `c5cc237` 的独立工作区复验旧 MVP。现行入口见 [README](../README.md)。

# MVP 使用与验收（2026-12-07）

PR [15](https://github.com/GB412/bearing_agent_system/pull/15)、
[16](https://github.com/GB412/bearing_agent_system/pull/16)、
[17](https://github.com/GB412/bearing_agent_system/pull/17)、
[18](https://github.com/GB412/bearing_agent_system/pull/18) 按顺序开发、测试、自审和集成。
唯一目标是 `feature/mvp-multi-agent-workflow`。未改 main、旧计算分支及用户未提交工作。
GitHub 禁止作者批准自己的 PR，自审以审查评论记录，不冒充独立审批。

## 启动

在新 checkout 中安装 `python -m pip install -e ".[dev]"`。API 密钥只从进程环境
`DEEPSEEK_API_KEY` 读取。材料/润滑目录使用已有的 RoBASCatalog/v1 JSON，
可用 `--catalog` 指定；原有 `scripts/extract_robas_catalog.py` 可从授权 ZIP 提取。
原版 EXE/CSV/参考 DATA 和密钥均不入 Git。

```powershell
python -m bearing_agent_system.chat_cli --model deepseek-chat --max-tools 12 `
  --catalog .bearing_agent/robas_catalog.json `
  --search-config examples/mvp_demo_search_config.json `
  --resources D:/path/to/RoBAS_Resources `
  --reference-data D:/path/to/reference43.txt --runs D:/short/mvp-runs
```

`mvp_demo_search_config.json` 的 40 W、790.3 MPa、100 ℃ 是指定历史演示工况的显式测试门槛，
不是通用工程标准。新设计应提供自己的适用限值。温度上限目前只能记录为未验证。
当前演示配置预算上限 5000、4 workers；先生成候选，初始覆盖所需预算不足时报告实际次数，不自动放宽。
Windows 建议短输出路径，尤其 checkout 本身很深时，避免原版 EXE/文件系统路径限制。

本机已经配置独立 worktree、虚拟环境和目录副本。直接运行该 worktree 的
`.bearing_agent/start-mvp.ps1`，会调用 `scripts/start_mvp_chat.ps1`，未设密钥时安全输入，
退出即清除该脚本设置的进程变量。该本机入口使用短目录 `D:/RotorStudio/bearing_mvp_runs`。
不需要更改原项目工作区。

保留 `/status /brief /trace /new /exit`，新增 `/result` 展示当前进程中本会话运行结果。
历史结果引用保存在原 ConversationStore 的 trace，重启后可通过 `/trace` 找到最近回执。
改设计条件时用 `/new` 开始独立任务；不支持计算中途修改或自动断点续算。

## 可复现的三轮演示

1. 我想设计一个深沟球轴承，先收集需求，暂不计算。轴承内径50mm，外径110mm，宽27mm。
2. 内圈转速6000rpm，外圈0rpm，单轴承径向载荷5000N，轴向载荷1000N，分析工作温度80摄氏度。
   内圈、外圈和钢球材料均明确采用高碳铬轴承钢，保持架材料明确采用中碳合金钢碳。
   油润滑，润滑剂明确采用VG32。锁定球径22.5mm、球数6、内圈曲率0.52、外圈曲率0.52。
   节圆直径在72到78mm之间优化。请保存这些参数，先不要计算。
3. 确认上述已经提供的需求，现在开始实际设计计算和优化。

第一轮缺项时由对话继续询问。第二轮只写需求。第三轮工具只发出 request_design_run，
总控通过来源/缺项/冲突、支持能力、资源和模板哈希检查后进入计算。
写入失败会在原 trace 中留下未解决路径，跨普通聊天保留，修正后才能计算。

## 实际验收证据

本机最终验收 `D:/RotorStudio/bearing_mvp_acceptance/live08/acceptance.json`：
真实 DeepSeek `deepseek-chat` + 原 Windows RoBAS_v2.exe，无替身求解器。
前两轮没有运行目录，第三轮完整执行五 Agent 链路。当前锁定条件下的完整网格有3个候选，
全部实际计算，可行3/3、求解异常0、返回2个有邻点证据的候选。
终止原因 `CONFIGURED_SPACE_EXHAUSTED`，8次预算未耗尽不代表漏算。

| 方案 | Dw mm | Z | Dpw mm | fi/fo | 功耗 W | 峰值应力 MPa | 池内邻点 |
|---|---:|---:|---:|---|---:|---:|---|
| 1 | 22.5 | 6 | 74 | 0.52/0.52 | 23.23 | 779.9 | 1/1 |
| 2 | 22.5 | 6 | 78 | 0.52/0.52 | 25.91 | 781.2 | 1/1 |

首个可行观测24.52 W到最佳观测23.23 W，相差1.29 W；不代表对基线设计的改进或全局最优。
三个回执均 PARSED、进程退出0；验收脚本独立核对实际 DATA 哈希、OUT 文件和候选不重复计算。
每次候选保留原 DATA/OUT、manifest、解析JSON、EXE和资源哈希、原运行目录。
校核报告位于 live08/runs/wf-a9ba3e790b4046a9/validation/validation.md。
原始失败尝试没有删除；此前工具槽格式、曲率中文名、写入修复误触发和 Windows 长路径问题
均有失败证据，最终通过案例独立存放，不混合计数。

复算完整真实验收（需要密钥环境和目录，输出必须为新目录）：

```powershell
python examples/mvp_live_acceptance.py --model deepseek-chat `
  --resources D:/path/to/RoBAS_Resources --reference-data D:/path/to/reference43.txt `
  --out D:/short/new-acceptance
```

离线测试与真实付费 API 测试分开：

```powershell
$env:ROBAS_DGB_REFERENCE_DATA = 'D:/path/to/reference43.txt'
python -m pytest -m 'not live' -q
ruff check .
git diff --check
# 已设置 DEEPSEEK_API_KEY 后，才显式运行付费回归
$env:RUN_DEEPSEEK_LIVE = '1'
$env:DEEPSEEK_MODEL = 'deepseek-chat'
python -m pytest tests/test_live_deepseek.py -q
```

最终离线425 passed、5 live deselected（已提供原模板，零跳过）；真实API旧回归5 passed；另有3项真实Supervisor否定/假设/只补参意图检查全部拒绝启动，证据在
`D:/RotorStudio/bearing_mvp_acceptance/supervisor-negative.json`。
正常/异常图集成、CLI原命令、空池/截断、不支持约束、缺资源、模型失败、最终指标缺失、
重复预筛禁止、拒绝写入后停止和跨轮修正均有离线覆盖。Ruff和diff检查通过。
Linux CI使用Python3.11；本机Python3.14。CI不运行付费API或商业EXE。

## 数据所有权与必要性审查

| Agent | 输入 → 输出 | 复用与新增边界 |
|---|---|---|
| Conversation | 用户 → DesignBrief、工具trace/revision | 原Agent/SQLite，新增启动工具，保留确认来源 |
| Supervisor | 状态/证据 → 有限决策 | supervisor.py仅有提示词/结构化决定；workflow.py固定图 |
| Design | Brief、PrescreenConfig → 候选池目录/报告 | design_agent.py独立入口；原完整网格与几何规则 |
| Optimization | 池目录 → 通用摘要/历史引用 | optimization_agent.py封装原optimize，算法/求解/约束不变 |
| Validation | 摘要 → 固定证据状态、LLM分析、报告 | validation_agent.py不重算候选或约束 |

没有注册中心、消息总线、队列、Agent基类、新历史数据库、轮次协议或自动重新设计。
State只保存Brief、小摘要、至多9个候选和文件引用，大池/历史在文件中。
Supervisor启动意图需LLM判断，普通链路确定性路由；异常/工程处置才再调用总控LLM。
最终答案和结果路径回写原 ConversationStore，让后续对话能看到真实结果。

## 工程限制

三个候选 convergence 均 UNKNOWN；温度上限 UNKNOWN_PRESCRIBED；材料供货、制造、公差和
适用性未审核，engineering_approved=false。数值门槛和池内80%邻域证据不能替代工程批准。
当前目标仅最小功耗，硬约束仅功耗和接触应力；温度显式标为未校核，寿命/油膜等不支持要求
会阻断优化。校核LLM可以提出建议，不能更改参数、扩大空间或启动重新设计。


## 实时进度回显（2026-12-07）

沿用本机 `.bearing_agent/start-mvp.ps1` 启动，退出旧进程后重启即可加载新代码。
本机启动配置 `.bearing_agent/mvp_search_config.json` 和仓库演示配置均设预算上限5000。
原 SearchConfig/独立历史调用的默认值保留，历史验收2000次的事实不变。

CLI立即显示需求、准入、总控模型、设计、优化、校核与汇总阶段，以及阶段进入/完成/停止。
阶段没有可信总量时仅显示活动与耗时。设计生成完候选后提示正在保存完整池。
优化显示执行完成、按原顺序保存的回执、达标/未达标/不可用计数、最低可行功耗与推荐数。
已完成数是预算使用，不是整体完成百分比；推荐仍需要原邻域证据，未达标不是执行失败。
TTY每秒原位置刷新紧凑状态行，批次/阶段里程碑另起一行保留完整摘要；窄终端截短状态行。
文件/管道输出每5秒一条状态，阶段与批次消息立即输出，5000条完成通知不会刷5000行。
等待模型或求解期间仍显示阶段/总耗时，计算期间显示距离最后保存回执的时间。
不估计不可靠的剩余时间，不因等待自动重试。终止原因区分预算耗尽、空间耗尽、清单稳定、
无新候选和异常。优化结束后继续显示校核/汇总，不把预算耗尽当作整个工作流完成。

新增progress.py仅包含可选回调和标准库CLI渲染器，无新Agent/消息总线/数据库/依赖。
工作线程在原评价完成后通知执行计数；原ex.map循环和历史顺序不变。
并发延迟测试比较启用/禁用进度的方案、计划统计、邻域与回执顺序，排除耗时字段后完全一致。
真实联调：`D:/RotorStudio/bearing_mvp_acceptance/progress01/acceptance.json`，DeepSeek+RoBAS，
5000预算、锁定后的3候选全部实算后空间耗尽，2推荐，首选23.23W/779.9MPa；DATA/OUT校验通过。
此实测验证进度接线与真实计算，未执行一轮5000次实算；5000通知节流另有离线测试。
