# 学业进度冻结预测离线评估

工具 `deploy/evaluate_student_progress.py` 只读两个 JSONL 文件，不读取实时数据库、聊天内容或调用模型，不训练和校准模型。适合先建立可复现评估口径，再收集真实历史样本。没有样本时生成 `no_eligible_samples` 报告，指标为 `null`。

## 输入契约

预测每行一条冻结快照，复用进度快照的字段，支持相同语义的 snake_case：

```json
{"accountId":1,"flowVersionId":"v1","asOf":"2026-09-01T00:00:00Z","featureCutoffAt":"2026-09-01T00:00:00Z","horizonDays":14,"modelVersion":"candidate-v1","completionProbability":0.6,"predictedFinishAt":"2026-09-10T00:00:00Z","confidenceInterval":{"lower":"2026-09-08T00:00:00Z","upper":"2026-09-12T00:00:00Z"},"coldStart":false}
```

- `accountId` 与 `flowVersionId` 是关联键；同一账号/版本/asOf/horizon/model 的重复预测会被拒绝，避免重复加权。
- `horizonDays` 默认 14，允许 1–365 的整数；所有时间必须显式携带时区。
- `featureCutoffAt` 不得晚于 `asOf`。旧快照省略该字段时默认视为 `asOf` 并计入 `implicitFeatureCutoffCount`；这依赖导出方对特征时点的声明，工具无法证明文件来源真实。
- 概率与预计日期允许 `null`，不预测仍进入覆盖率分母。未校准基线可供离线比较，不能因此宣称准确性。
- 支持数据库导出字段 `confidence_interval_json` 与 `evidence_json`；若未显式提供 `coldStart`，依据 `evidence.submissionCount == 0` 统计冷启动。
- 在生产采集时冻结当时预测；禁止用今天的节点最终状态回填过去的预测。若历史变更没有保存，就从现在开始收集，不重建看似准确的历史特征。

标签每个账号/流程版本一行，必须有完整观察终点：

```json
{"accountId":1,"flowVersionId":"v1","observedThrough":"2026-12-01T00:00:00Z","completedAt":"2026-09-11T00:00:00Z"}
```

未完成必须显式写 `completedAt: null`；缺失字段不等于未完成。`observedThrough` 是已确认连续观察到的时间，不可直接使用导出时间冒充；晚于评估截止或 `completedAt > observedThrough` 都会拒绝。重复标签拒绝；若流程重新开放，应使用新的版本/预测目标定义，不能把当前完成状态当成不可变完成标签。

## 时间切分与指标

- 预测按 `asOf` 切到 train、validation、test。这里只分组报告，不执行训练。
- train 的整个预测窗口不得越过 `trainEnd`，validation 不得越过 `validationEnd`；越界窗口被剔除。
- 测试窗口必须在 `evaluatedAt` 前结束；标签观察还必须覆盖 `asOf + horizonDays`。即使较早已完成，也要求完整窗口成熟，避免只纳入早完成者造成偏差。
- `completedAt <= asOf` 的已完成学生剔除；窗口结束后才完成标记为负例。已完成与空观察记录都有独立过滤计数。
- 输出 Brier、概率覆盖率、10 个校准分桶、ECE、冷启动和无预测计数。完成日期 MAE 和区间覆盖率只针对窗口内完成者，有独立分母；对未完成者不捏造完成日期，因此不能用该 MAE 单独宣称全体预测准确。
- 相同学生的多条快照彼此相关，报告不声称独立样本置信区间。JSON 按模型和时间分组，Markdown 仅显示聚合结果，不输出学生标识。

## Windows 运行

在仓库根目录使用隔离环境，所有输出和临时文件放 D 盘：

先导出实际冻结的进度快照。SQLite 使用 URI `mode=ro`、`query_only` 和一致性读事务，只读取 `student_progress_snapshots.payload_json`，不调用实时进度计算；旧 `rules-v1` 和缺少冻结 payload 的记录不会补建为历史预测。

```powershell
& ./deploy/run_isolated.ps1 -Project moyin -PythonArguments @(
  'deploy/export_student_progress.py',
  '--database', 'D:/moyin/data/moyin.db',
  '--output', 'D:/evaluation/frozen.jsonl',
  '--from', '2026-09-01T00:00:00Z',
  '--until', '2026-12-01T00:00:00Z'
)
```

`--from` 包含边界，`--until` 不包含边界，二者可省略。输出必须尚不存在，且不能覆盖数据库；同目录临时文件在写完后通过原子硬链接发布到最终文件，避免竞争写入覆盖已有结果。Windows 输出必须位于 D 盘，此原子发布方式需要本地 NTFS 等支持硬链接的文件系统。导出只包含冻结进度字段，不读取记忆或教师风险表。

导出器不会采集完成标签。标签应来自另行记录的完成事件和可证实的持续观察记录，不能用实时 `flow_instances` 最终状态或导出时间假定整个预测窗口都被连续观察。没有这类标签时可以导出预测，评估报告只能显示缺少标签，不能宣称预测有效。

准备标签后运行评估：

```powershell
& ./deploy/run_isolated.ps1 -Project moyin -PythonArguments @(
  'deploy/evaluate_student_progress.py',
  '--predictions', 'D:/evaluation/frozen.jsonl',
  '--outcomes', 'D:/evaluation/outcomes.jsonl',
  '--evaluated-at', '2026-12-01T00:00:00Z',
  '--train-end', '2026-10-01T00:00:00Z',
  '--validation-end', '2026-11-01T00:00:00Z',
  '--output-json', 'D:/evaluation/report.json',
  '--output-md', 'D:/evaluation/report.md'
)
```

报告包含两个输入文件 SHA-256、时间切分配置、过滤计数和适用限制。工具不发送通知、不修改学生状态、不生成心理/认知诊断。阈值选择、部署效果和提醒实验仍需独立验证。
