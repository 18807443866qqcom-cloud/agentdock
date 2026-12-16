# AgentDock

**给通用 AI 助手加一层「任务分配器 + 进度监控 + 成果验收」的本地工程。**

AgentDock 不是另一个聊天机器人，而是一套可被通用助手（WorkBuddy / Claude Code 等）调用的**本地调度后端**：需求进来先分诊，判断要不要分流；要分流就拆成多任务按角色派给不同的模型 CLI，插件只负责分发、实时进度检测和差异验收，成果由主控助手验收后再汇总交付。

- 纯本地、标准库为主，不需要云端服务；模型 CLI 由你自己安装配置。
- 所有写入限定在隔离工作区，原工程只读。
- 预算账本（SQLite）记账、Codex / Gemini 在进程启动前硬拦截。
- 提供 MCP stdio 服务器、Web Studio、WPF 悬浮侧边栏，以及一个 `UserPromptSubmit` 分诊钩子，杜绝"静默跳过判断"。

---

## 它能做什么

| 能力 | 说明 |
|---|---|
| 需求分诊 | `triage.py` 纯本地规则、零模型调用，输出 `general` / `template` / `workflow`；不再以技术栈为由拒绝需求 |
| 多任务分流 | `workflow_runner.py` 按角色路由（`policy.route_for`），支持依赖顺序、重试、续跑、预算耗尽阻塞 |
| 全权限 CLI 执行 | `agent_edit` 任务：把源工程复制成隔离副本，CLI 以该副本为 cwd 直接改文件、跑命令、用工具；插件不解析/不改写/不限制输出格式，只做快照差异检测 |
| 传统单文件任务 | `code_file` / `doc` / `html_file` 仍是"模型输出当数据校验后写入"，含本地编译、JS 语法检查、无头浏览器渲染截图 |
| 实时进度 | `live.json` / `live.text.txt` / `live.stdout.txt` / `live.stderr.txt` 三路终端镜像，`dock.json` 推送阶段/PID/耗时/用量 |
| 审计与验收 | 每次运行产出 `report.md`、`task_results.json`、`budget_rows.json`、`edit_*.diff.txt`；主控助手按 `owner_acceptance` 清单验收 |
| 分诊钩子 | `hooks/user-prompt-submit/` 在每轮对话开始前自动跑分诊并注入结论，另写审计日志 |

### 任务类型

`code_file`（纯 C# 单文件）· `doc`（Markdown）· `review`（只读独立审核）· `html_file`（单文件 HTML5 应用/小游戏）· `agent_edit`（现有工程改造 / UI 美化 / 重构 / 其它技术栈）

### 默认角色路由（save 模式）

开发类（`feature_crud` / `docs_config`）主选 **CodeBuddy**，审核类（`qa_test` / `audit`）主选 **DeepSeek DSH**，互为备份。可在 `routes.json` 调整。DSH 走 `--permission-mode danger-full-access`，CodeBuddy 走 `--tools default --permission-mode bypassPermissions --dangerously-skip-permissions`。

---

## 快速开始

```bash
git clone <your-fork-url> agentdock
cd agentdock
python -m unittest discover -p "test_*.py"     # 回归测试，无需模型 CLI
python dispatch.py "生成一个单文件 HTML 小页面，标题显示 Hello"          # 只看计划，零模型调用
python dispatch.py "生成一个单文件 HTML 小页面，标题显示 Hello" --run     # 真实执行
```

完整安装（Python 版本、可选 CLI、环境变量、MCP 配置、钩子配置）见 **[install.md](install.md)**。

---

## MCP 工具

`mcp/agentdock_mcp.py` 是 stdio MCP 服务器，复用 `ui/server.py` 的后台接口，暴露：

`agentdock_triage`（每轮先分诊）· `agentdock_list_templates` · `agentdock_preview`（免费预览）· `agentdock_run` · `agentdock_resume` · `agentdock_status` · `agentdock_get_artifact`

把 `mcp.json.example` 里的占位符改成本地实际路径后，合入你的客户端 MCP 配置即可。返回的 `owner_acceptance` 要求主控助手先读报告/差异清单/审核结论核验质量，过关后才汇总交付给用户。

## Web Studio 与侧边栏

- Studio：`python ui/server.py --port 8765 --no-browser`，浏览器打开 `http://127.0.0.1:8765`；含任务输入、计划预览、流水线、Agent 卡片、预算、三路实时终端、产物浏览。
- WPF 悬浮侧边栏：`build-dock.ps1` 编译 `AgentDock.cs` + `AgentCard.cs`，`AgentDock.exe --check` 可生成自检截图；工作态/待机态两套动效，尊重系统"关闭动画"设置。

## 分诊钩子

`hooks/user-prompt-submit/` 提供 `UserPromptSubmit` 钩子模板：每轮用户提交需求时自动跑 `triage.py`（零模型调用），把 `decision / need_plugin / 理由 / 计划任务数` 注入上下文，`need_plugin=true` 时附加强制流程。任何异常都静默降级、绝不阻塞对话；每次判定写入审计日志，便于核查"这一轮到底走没走判断"。路径需在模板里改成你自己的安装位置。

---

## 安全边界

- 所有生成文件写入 `<AGENTDOCK_HOME>/experiments/` 下的隔离工作区，通过路径白名单与穿越检查；`agent_edit` 的隔离副本整体视为成果，不执行非成果文件清理，是否合并回原工程由主控助手验收后决定。
- `workspaces.json` 约定每个代理的 `成果/` 与 `临时/` 目录，交付前清空非成果文件。
- 预算是**预估预留**上限，实际用量按回执如实结算，不在中途掐断 CLI；Codex / Gemini 硬禁。
- 仓库内不含任何真实密钥、本机绝对路径或个人数据；`*_API_KEY` 均为**环境变量名**，值由你在本机设置，不入库。

## 测试

```bash
python -m unittest discover -p "test_*.py"
```

覆盖分诊三分支、多任务成功/重试/续跑/路径穿越/预算耗尽、HTML 产物校验、流式回执归一化、`agent_edit` 差异检测与副本保护、工作区清理等。

## License

MIT — 见 [LICENSE](LICENSE)。
