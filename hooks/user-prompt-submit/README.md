# UserPromptSubmit 分诊钩子模板

在**每轮用户提交需求时**自动跑一次本地分诊（`triage.py`，纯本地规则、零模型调用、零额度），把结论注入对话上下文，杜绝"静默跳过判断"。

## 配置

1. 把 `settings.json.example` 的 `<AGENTDOCK_HOME>` 换成你的仓库绝对路径，把里面的 `hooks.UserPromptSubmit` 片段合入客户端的 `settings.json`（不要覆盖已有的 `hooks` 键）。
2. 若 `python` 不在 PATH，设置环境变量 `AGENTDOCK_PYTHON` 指向你的解释器；也可设置 `AGENTDOCK_HOME` 覆盖脚本推断的仓库根。
3. 客户端可能需要重载配置或重启才会生效。

## 行为

- `need_plugin=true` → 注入 `decision / 理由 / 计划任务数` 和强制流程（不得由通用助手直接做工程任务，按结论走 `agentdock_run`，返回后按 `owner_acceptance` 验收）。
- `general` → 只注入一行"不需要 AgentDock"，噪音很小。
- 斜杠命令 / 空内容 → 不注入。
- 任何异常 → 静默降级、输出空、exit 0，**绝不阻塞对话**。
- 每次判定追加到 `~/.agentdock/triage-hook-events.jsonl`（时间、decision、need_plugin、任务数、需求前 100 字），便于审计"这一轮到底走没走判断"。

## 自检

```bash
echo '{"hook_event_name":"UserPromptSubmit","prompt":"帮我美化一下侧边栏界面，加两套动效"}' \
  | bash agentdock-triage-hook.sh
```

应输出 `decision=workflow | need_plugin=True` 与强制流程；换一句闲聊应输出 `decision=general | need_plugin=False`。
