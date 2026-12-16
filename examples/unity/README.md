# 示例 Unity 工程骨架

M1 单文件 C# 模板流水线（`m1_runner.py`）需要一个源 Unity 工程来复制 `Assets/Scripts` 到隔离工作区，并在运行前后校验该源目录未被改动。

这里放一个最小骨架，保证 `python -m unittest discover -p "test_*.py"` 在无 Unity 工程的机器上也能跑通。接你自己的项目时，设置环境变量即可：

```bash
export AGENTDOCK_UNITY_SCRIPTS=/path/to/YourProject/Assets/Scripts   # macOS/Linux
set AGENTDOCK_UNITY_SCRIPTS=C:\path\to\YourProject\Assets\Scripts        # Windows
```

详见根目录 `install.md`。
