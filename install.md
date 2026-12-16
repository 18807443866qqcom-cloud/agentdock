# 安装与配置

## 1. 前置条件

| 组件 | 是否必需 | 用途 |
|---|---|---|
| Python 3.10+ | 必需 | 核心调度、分诊、网关、MCP、Studio（核心部分只用标准库） |
| DSH CLI (`dsh headless`) | 可选 | 审核/备用通道；不装则对应任务会被路由/可用性检查拦截 |
| CodeBuddy CLI (`codebuddy -p`) | 可选 | 开发主通道 |
| Node.js | 可选 | `html_file` 任务的内联 JS 语法检查（`node --check`） |
| Microsoft Edge | 可选 | `html_file` 任务的无头渲染截图 |
| .NET Framework 4.x csc | 可选 | WPF 侧边栏编译与 C# 单文件本地编译 |

> 没有任何模型 CLI 也能跑通全部回归测试，并可用 `python dispatch.py "<需求>"` 免费查看分诊与计划（零模型调用、零额度）。

## 2. 安装

```bash
git clone <your-fork-url> agentdock
cd agentdock
python -m venv .venv          # 可选
.venv\Scripts\activate        # Windows
python -m unittest discover -p "test_*.py"
```

下文用 `<AGENTDOCK_HOME>` 指代这个仓库根目录。不要提交 `runs/`、`experiments/`、`.venv/`、`*.db`、`*.exe`、`*.png` —— `.gitignore` 已处理。

## 3. 环境变量（值只放本机，不入库）

| 变量 | 说明 |
|---|---|
| `BAILIAN3_API_KEY` | 若使用 `dsh-bailian.yml` 的百炼路由，设置为你的 DashScope 兼容接口密钥。**这是环境变量名，仓库里不含任何密钥值。** |
| `DEEPSEEK_API_KEY` | 可选，DSH 官方额度路由（默认配置不使用） |
| `AGENTDOCK_UNITY_SCRIPTS` | M1 模板流水线要复制的 Unity 工程 `Assets/Scripts` 绝对路径；不设置则用 `examples/unity/Assets/Scripts` |
| `AGENTDOCK_PROTECTED_ROOTS` | 额外的受保护目录，用系统路径分隔符（`;` on Windows）分隔；`sandbox.py` 会拒绝与这些目录重叠的工作区 |

DSH 的凭据注入建议用 CLI 包装脚本在启动子进程时从本机凭据库/用户环境变量读取，不要在配置文件里落盘明文。`clients.py` 的 `check_profile()` 会在每次 DSH 调用前核对 `dsh-bailian.yml` 的 provider / model / apiKeyEnv / baseURL。

## 4. 配置文件

| 文件 | 作用 |
|---|---|
| `budget.json` | 预算上限（调用数、Token、各通道限额、运行时长、修复轮次） |
| `config.json` | 并行度、超时、effort、引擎、`call_hard_timeout` |
| `routes.json` / `runtime.json` | 角色路由与三档策略（默认 `save`，`allow_codex=false`） |
| `workspaces.json` | 桌面工作空间约定；`root` 为占位符 `<AGENT_WORKSPACES>`，改成你自己的目录 |
| `dsh-bailian.yml` / `lean.yml` | DSH patch overlay；百炼路由与精简工具集 |
| `templates/*.json` | 单文件模板与契约 |

全权限模式下，含 `agent_edit` 的计划会自动放宽资源上限（`workflow_runner._relax_cfg`），但不会限制 CLI 能力；Codex 硬禁与预算记账始终保留。

## 5. 接入 MCP 客户端

复制 `mcp.json.example`，把 `<AGENTDOCK_HOME>` 与 Python 解释器路径改成本机实际值，合入客户端的 MCP 配置（例如 `~/.workbuddy/mcp.json` 的 `mcpServers`）。自定义连接器通常需要在客户端里「信任/启用」一次才会生效。

```
agentdock_triage        每轮先分诊（也可由 UserPromptSubmit 钩子自动完成）
agentdock_preview       免费预览计划
agentdock_run            真实执行（会消耗额度）
agentdock_resume         续跑
agentdock_status         查看状态
agentdock_get_artifact   读取 report.md / edit_*.diff.txt / 产物
```

## 6. 可选：分诊钩子

见 `hooks/user-prompt-submit/README.md`。把脚本里的 `<AGENTDOCK_HOME>` 换成你的安装路径，再在客户端 `settings.json` 的 `hooks.UserPromptSubmit` 注册即可。钩子只做本地分诊与结论注入，异常时静默降级、绝不阻塞对话。

## 7. 可选：Studio 与侧边栏

```bash
python ui/server.py --port 8765 --no-browser    # 打开 http://127.0.0.1:8765
powershell -File build-dock.ps1                  # 编译 WPF 侧边栏
```

## 8. 验收闭环

1. 先分诊：`python dispatch.py "<需求>"` 或 `agentdock_triage`。
2. `workflow` 展示任务/角色/目标/预算，`--run` 或 `agentdock_run` 执行。
3. 读 `runs/<run>/report.md`、`outputs/task_results.json`、`outputs/budget_rows.json`；`agent_edit` 另读 `outputs/edit_<task>.diff.txt` 与 `edit_<task>.json`。
4. 核对任务全部完成、Codex 调用为 0、预算与差异清单；质量过关后由主控助手汇总交付，`agent_edit` 的改动是否合并回原工程由你决定。
