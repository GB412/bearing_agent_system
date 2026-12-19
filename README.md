# Bearing Agent System

单列深沟球轴承设计工作台。需求 Agent 整理工况、权限、目标和约束。方案设计 Agent 建立技术路线并粗筛，总控 Agent 调度搜索和修订，诊断 Agent 分析工程证据。数值优化模块使用本地 RoBAS 评价候选。

## 启动工作台

在项目根目录使用 Python 3.11 或更新版本。首次安装执行 `python -m pip install -e ".[agent]"`。开发和测试使用 `python -m pip install -e ".[dev]"`。

仅查看历史结果可运行以下命令，不需要 API 密钥或求解器。

```powershell
python -m bearing_agent_system.mas_web --history-only
```

实际设计需要在本机指定授权资源目录和已核对的参考 DATA 文件。以下路径为示例。可通过环境变量 `DEEPSEEK_API_KEY` 提供密钥，也可启动时按提示输入。

```powershell
python -m bearing_agent_system.mas_web --resources "D:/path/to/RoBAS_Resources" --reference-data "D:/path/to/reference43.txt"
```

打开 [本地工作台](http://127.0.0.1:8765/)。默认结果目录为 `.bearing_agent/mas_web_runs`。命令行入口为 `python -m bearing_agent_system.mas_cli`，使用相同的资源参数。

用户授权和计算域分开展示。没有可行前沿时，零阈值约束的正违约量按本路线历史中同一约束的最大有效违约量归一化，仅供邻域搜索排序。模型内满足约束仍需独立工程验证。

## 组件与验证

| 入口 | 用途 |
|---|---|
| `mas_web` | Web 工作台与历史 JSON 查看 |
| `mas_cli` | 命令行设计，使用 `/run` 启动 |
| `requirement_cli` | 单独调试需求与授权，导出 RequirementBrief |
| `robas_dgb_cli` | 由 DGBDesignBrief/v2 和候选参数生成 DATA |
| `robas_solve` | 独立调用求解器或回放现有 DATA |

各入口均可用 `python -m bearing_agent_system.<入口> --help` 查看参数。独立求解工具的输入合同与工作台的需求对象不同。

```powershell
python -m pytest -q -m "not live"
ruff check .
```

[真实需求回归](tests/test_live_deepseek.py)覆盖工业传动与高温循环泵。仅在设置 `DEEPSEEK_API_KEY` 和 `RUN_DEEPSEEK_LIVE=1` 后运行 `python -m pytest -q -m live`，会产生 API 费用。

[物理计算验收](docs/PR01_PHYSICS_ACCEPTANCE.md) · [优化验收](docs/PR03_OPTIMIZATION_ACCEPTANCE.md) · [多 Agent 验收](docs/PR07_MAS_ACCEPTANCE.md) · [配合与游隙审计](docs/PR03_FIT_CLEARANCE_AUDIT.md)

早期 MVP 的 `chat_cli`、五变量网格预筛、SQLite 对话接口与知识检索已移除。复现实验时请在独立工作区使用历史提交 `c5cc237`。既有历史文档和实验记录按其标注的版本解读。
