# 契约：PhantomWayfarer.EmperorSkillCooldown

产出单个纯 C# 源文件（文件名 `EmperorSkillCooldown.cs`），命名空间 `PhantomWayfarer`，`public sealed class EmperorSkillCooldown`。

约束：
- 只使用 `System` 命名空间，不引用 `UnityEngine` 或任何外部库；兼容 Unity 2022.3 的 C# 9。
- 不包含静态可变状态，多个实例必须互不影响。
- 只做冷却计算，不接管现有 Boss 技能系统。

## API 契约（签名与语义必须完全一致）

- `public EmperorSkillCooldown(float normalCooldown, float furiousCooldown)`
  - 负数按 0 处理。
  - 初始状态：普通状态（`IsFurious == false`）、未暂停（`IsPaused == false`）、剩余冷却 0（就绪）。
- `public float NormalCooldown { get; set; }`、`public float FuriousCooldown { get; set; }`
  - setter 把负数按 0 处理。
  - 修改当前状态对应的上限时，`Remaining` 必须被钳制到新上限以内。
- `public bool IsFurious { get; }`
- `public bool IsPaused { get; }`
- `public bool IsReady { get; }`：`Remaining <= 0` 时为 true。
- `public float Remaining { get; }`：剩余冷却秒数，恒满足 `0 <= Remaining <= 当前状态冷却上限`。
- `public float Progress { get; }`：归一化冷却进度，0 表示刚重置为满冷却，1 表示已就绪；当前上限 `<= 0` 时返回 1；恒在 `[0, 1]`。
- `public void SetInitialCooldown(float seconds)`：`Remaining = clamp(seconds, 0, 当前状态上限)`；负数按 0；不改变暂停状态。
- `public void Tick(float deltaTime)`：
  - 暂停或 `deltaTime <= 0` 时不做任何改变（负时间不得让冷却增长）。
  - 否则 `Remaining = max(0, Remaining - deltaTime)`；超大 `deltaTime` 必须安全归零，不得出现负值或 NaN/Infinity。
- `public void SetFurious(bool furious)`：
  - 切换到同一状态为无操作。
  - 切换状态时保留冷却进度比例：`ratio = oldMax > 0 ? clamp(Remaining / oldMax, 0, 1) : 0`，然后 `Remaining = ratio * newMax`（`newMax` 为新状态上限）。
  - 多次往返切换不得产生累积漂移（允许浮点误差）。
- `public void ResetCooldown()`：技能释放后重置为当前状态的满冷却（`Remaining = 当前上限`）；不改变暂停状态。
- `public void Pause()` / `public void Resume()`：幂等；暂停期间 `Tick` 不减少 `Remaining`，恢复后继续。
- 零冷却的边界：上限为 0 时 `Remaining` 恒为 0、`IsReady == true`、`Progress == 1`，`ResetCooldown` 与 `SetFurious` 不得除零。
