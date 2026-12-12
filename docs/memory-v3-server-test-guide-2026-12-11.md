# MemoryAgent v3 服务器实测手册

本手册用于在服务器上评估 v3 一致性审核，**不授权直接覆盖线上代码**。默认由你在服务器终端执行命令，助手负责根据你回传的输出判断状态。

## 0. 先决条件

- 只在**专用测试流程**上验证，不使用真实教学流程。
- `MEMORY_HISTORY_BACKFILL_ENABLED` 必须为 `false`，本次实测不启用历史补建。
- 本次实测不核对跨教师记忆，也不验证迁移前的历史数据补建。
- 必须先核对服务器文件基线（见第 1 步），未核对前禁止假设某文件已生效。

## 1. 只读预检

上传 `deploy/memory_v3_preflight.py`（不需要它是最新线上代码的一部分，单独执行即可）：

```
python3 $HOME/moyin/deploy/memory_v3_preflight.py \
  --database $HOME/moyin/storage/app.db \
  --runtime-root $HOME/moyin/backend/runtime/memory-agent \
  --env-file $HOME/moyin/backend/.env \
  --json
```

- 该脚本以 SQLite `mode=ro` 打开数据库，不写库、不启动 owner、不调用模型。
- 退出码 0：`ready_for_operator_review`；退出码 2：`blocked`，按报告字段排查。
- 报告中 `runtime.files[*].sha256` 用于与本地候选清单比对，确认运行文件一致。
- 报告不会输出学生内容、模型密钥或 `.env` 全文。

## 2. 确认文件身份

对候选清单中每个路径执行：

```
git hash-object <path>
```

与 `docs/superpowers/plans/2026-12-11-memory-v3-candidate-manifest.md` 中的 SHA-1 逐项比对。**任意一项不一致都不能继续**，先说明差异再处理。

## 3. 记录服务器基线

```
cd $HOME/moyin
git rev-parse HEAD
systemctl --user status moyin-backend.service | head -5
```

## 4. 开启 v3 并观察

在 `backend/.env` 设置 `MEMORY_CONSISTENCY_V3_ENABLED=true`，保持补建关闭，然后重启：

```
systemctl --user restart moyin-backend.service
```

重启后重新执行第 1 步，确认报告中 `configuration.v3Enabled` 为 `true`。


## 4a. 先确认线上代码是否已含本轮改动

在打开开关之前必须先确认：如果服务器上的 `backend/app/services/memory_consistency_v3.py` 等文件不是本轮候选版本，打开 `MEMORY_CONSISTENCY_V3_ENABLED=true` 会让 v3 作业直接失败（作业进入重试队列，节点保持审核中，不会误判）。

判定方式：对第 2 步中 `backend/app/services/memory_consistency_v3.py`、`backend/app/repositories/audit_jobs.py`、`backend/app/core/database.py` 三处执行 `git hash-object`，与候选清单一致才继续。

## 5. 测试场景与预期

**场景 A：无可比记忆 → 放行**

- 用没有历史记忆的测试学生提交表单。
- 预期：节点直接通过，动作记录 `reasonCodes = ["no_comparable_memory"]`，不产生冲突提示。

**场景 B：与已有值一致 → 放行**

- 先通过一次表单（产生记忆），再以相同值重复提交。
- 预期：通过，`matched_existing`。

**场景 C：新值不兼容 → 退回并要求确认**

- 以与历史值不兼容的新值提交。
- 预期：学生看到“本次填写与本人已有信息存在差异…”，可修改或点击“确认本次填写正确”。

**场景 D：确认后重新核对**

- 点击确认后节点回到审核中，后台重新跑一次，按当前候选判定。
- 预期：确认**不直接通过**；只有重跑结果无冲突才通过。

**场景 E：模型不可用 → 保持审核中**

- 临时关闭模型配置后提交。
- 预期：节点保持“审核中”，不判冲突、不判通过，日志中可见技术失败原因。

## 6. 只读观察

拿到状态后可回传以下命令输出（不含密码、密钥）：

```
python3 $HOME/moyin/deploy/memory_v3_preflight.py --database $HOME/moyin/storage/app.db \
  --runtime-root $HOME/moyin/backend/runtime/memory-agent \
  --env-file $HOME/moyin/backend/.env
```

`database.auditJobCounts` 用于观察 pending/running/succeeded/failed 的分布，判断是否出现堆积。

## 7. 回退

- 关闭开关：把 `MEMORY_CONSISTENCY_V3_ENABLED` 改回 `false` 并重启。
- 已存在的 v3 作业会继续按自身策略版本跑完，不会退回旧协议；如需清理，按审计记录逐条处理，不批量删数据。
- 代码回退以第 3 步记录的基线为准。

## 8. 本次未覆盖（如实说明）

- 历史补建、跨教师核对、迁移前历史数据。
- Excel 以外的附件格式。
- 真实模型返回异常格式时的长尾表现。
- 生产库数据迁移演练（本次只在隔离库验证过建表逻辑）。