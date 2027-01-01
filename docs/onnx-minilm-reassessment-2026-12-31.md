# ONNX MiniLM 再评估（2026-12-31）

结论：**值得接入，但当前不应直接启用。** 第一阶段应把它作为本地、受证据门控的中文情绪表达分类器；第二阶段才考虑对确定性候选做受限蕴含/矛盾判断。它不能替代 DeepSeek MemoryAgent，也不能直接变成开放域向量搜索。

## 当前线上事实

111 当前运行的后端是 r9 固定 SHA。实际核对结果如下：

| 项目 | 状态 |
| --- | --- |
| `onnxruntime` | 已安装 1.20.1，CPU provider 可用 |
| `tokenizers` | 未安装，模型无法初始化 |
| `numpy` | 已安装 2.4.6 |
| ONNX、tokenizer、config | 均未部署 |
| `validation-report.json` / `release.json` | 均未部署 |
| `release_status()` | `candidate`，原因是独立语义审查未完成 |
| 服务器磁盘 | `/ai` 约 13 GiB 可用；模型制品约 125 MB，但下载临时文件和缓存应额外预留空间 |
| 额外 API Key | 不需要 |

当前固定模型候选是 `onnx-community/multilingual-MiniLMv2-L6-mnli-xnli-ONNX`，revision `ca5daf3d11b6c4b3143b1f4602a2edfb64c3ad7e`。适配器固定了模型、tokenizer、config 的尺寸与哈希，使用 CPUExecutionProvider、2 个内部线程和 1 个外部线程。

## 发现的接入阻塞

`local_semantic_model.model_root()` 直接对 `cognitive_semantic_model_root` 做 `Path.resolve()`。默认值是相对路径 `storage/cognitive-models/minilm-nli-v1`，它会相对于后端进程的当前工作目录解析。线上后端的 `STORAGE_ROOT` 已指向 `/ai/users/huangwy/moyin-r9-live/runtime/backend/storage`，但当前默认模型路径会落到 `/ai/users/huangwy/moyin-releases/<SHA>/backend/storage/...`。因此只把制品放进 runtime storage，服务仍然会返回 candidate/unavailable。

接入前必须二选一：

1. 在 systemd drop-in 明确设置绝对路径 `COGNITIVE_SEMANTIC_MODEL_ROOT=/ai/users/huangwy/moyin-r9-live/runtime/backend/storage/cognitive-models/minilm-nli-v1`；或者
2. 修改配置解析，让相对 `cognitive_semantic_model_root` 相对于 `STORAGE_ROOT` 解析，并为相对路径增加测试。

我建议采用第 2 种作为长期修复，同时在发布 drop-in 中暂时显式写绝对路径，避免运行目录改变后再次漂移。

## 能力边界

MiniLM 是 NLI 模型。通过固定假设句，它可以支持“本人文本是否蕴含某个受控情绪表达”这类弱信号，也可以支持确定性候选之间的蕴含/矛盾复核。它不能判断真实内心，不能把低分、迟交或助手安慰直接转成负面情绪，也不能确认实体身份、关系、授权或记忆提交权限。

情绪识别仍必须保留当前规则：本人当前表达、否定/引用/反讽拒判、512 token 限制、`entailment >= 0.80` 且相对优势至少 `0.35`、结果标记为未校准弱信号。学生页面不能直接展示原始分数，管理员不能获得学生私聊或私人评估结果。

语义搜索只能采用“确定性候选 → ONNX 受限重排/蕴含判断”的增量方案。NLI 模型不是 embedding，不能直接建立向量索引；开放域搜索仍需另行选择 embedding 模型。MemoryAgent 的复杂抽取继续使用 DeepSeek，授权、代次、证据和 commit 仍由 Python 宿主控制。

## 接入工作量与顺序

1. 修复模型根路径并加入配置测试；安装并锁定 `assessment` extra（`onnxruntime==1.20.1`、`tokenizers==0.22.1`、`numpy<3`），不改 AstrBot 环境。
2. 从固定 revision 获取三类制品，记录尺寸、SHA、来源和许可证；不得由运行时联网下载。
3. 用独立中文情绪基准和受限 NLI 基准评估，覆盖本人自述、否定、引用、反讽、长文本、中英文混合、蕴含、矛盾和低置信样本。
4. 生成哈希绑定的 `validation-report.json` 与 `release.json`，只有 `approved` 才允许 `published_model()`。
5. 测量冷启动、单次推理、并发、峰值内存和超时；限制 worker 并发，确保不挤压 MemoryAgent 和 API。
6. 先只接情绪表达路径，保持默认关闭/受用户同意控制；通过删除、撤权、代次和缓存失效验收后，再评估语义重排。

## 资源和成本判断

不需要新增 API Key，也没有按次模型费用。成本是约 125 MB 制品、Python 依赖、一次性基准和 CPU 推理。服务器内存充足，但磁盘已接近 98% 使用率，必须把模型、缓存和验证报告放在 `/ai` 的固定私有目录，并清理临时下载文件。CPU 预算必须以实测为准，不能用模型大小推断延迟。

## 最终建议

当前保持 `partial + deterministic` 是正确的生产策略。下一步可以在独立副本完成 P0 制品、路径修复和基准，不需要停线上服务；只有通过独立中文基准、许可证审查、资源测量和批准文件后，才在维护窗口启用情绪路径。语义搜索接入应排在情绪路径之后，不能把 ONNX 制品安装完成误报为全局 Memory 搜索已完成。
