# MiniLM ONNX 情绪识别与受限语义能力跟进

版本：v1.0。日期：2026-12-30。状态：**实现代码已存在，模型文件未在服务器批准启用，语义接入仍需完成。**

本文单独记录项目中的 MiniLM ONNX 工作，明确它与 DeepSeek MemoryAgent 的边界。ONNX 负责本地、可重复、受限的分类判断；DeepSeek 负责需要复杂推理的抽取和生成。两者不能通过配置同一个 Key 相互替代。

## 1. 已确定的使用范围

### 1.1 情绪识别

MiniLM ONNX 原始设计用于情绪/心理信号识别。现有适配器通过固定假设句调用 NLI 模型，输出 entailment、neutral、contradiction 概率，并由宿主规则决定是否产生情绪信号。该路径保留为 ONNX 的首要用途。

当前情绪门槛包含：

- entailment 概率至少 `0.80`；
- entailment 相对 neutral/contradiction 的优势至少 `0.35`；
- 输入超过 512 token 时拒绝；
- 模型、标签映射、版本和发布指纹必须通过宿主校验。

### 1.2 受限语义识别

同一个 NLI 模型可以增加第二个适配器，用于以下受限任务：

- 候选文本是否表达同一事实；
- 两个事实是否矛盾；
- 文本是否蕴含某个已登记类别；
- 对确定性筛选出的候选记忆做二次重排。

该适配器不得直接确认实体身份、关系或用户授权，也不得把模型分数当作 Memory 提交权限。

### 1.3 不包含的能力

MiniLM ONNX 不是通用聊天模型，也不是完整的向量 embedding 服务。它不能单独承担开放域语义搜索、复杂长期记忆理解、跨用户实体合并或学生可见内容生成。MemoryAgent 的复杂抽取继续使用 DeepSeek；Memory 的来源、授权、校验和提交继续由 Python 宿主控制。

## 2. 当前代码和模型基线

| 部件 | 当前状态 |
| --- | --- |
| `backend/app/services/local_semantic_model.py` | 已有冻结 ONNX NLI 适配器、文件校验、发布状态和 CPU 推理入口 |
| 模型来源 | `onnx-community/multilingual-MiniLMv2-L6-mnli-xnli-ONNX` |
| 固定版本 | `ca5daf3d11b6c4b3143b1f4602a2edfb64c3ad7e` |
| ONNX 文件 | 约 107MB，固定 SHA-256 |
| tokenizer | 约 17MB，固定 SHA-256 |
| 推理后端 | `onnxruntime`，`CPUExecutionProvider`，2 个内部线程、1 个外部线程 |
| 当前服务器状态 | 模型目录/批准发布文件未准备好，运行时会返回 `semantic_index_unavailable` 或候选状态 |
| MemoryAgent 抽取 | 继续使用 DeepSeek；本轮真实统一用户闭环已通过 |
| `search_memories` | 目前以确定性检索为主；语义索引接入尚未完成 |

模型运行时禁止自动下载、执行远程代码或接受未固定哈希的替换文件。

## 3. 需要完成的工作

### P0：模型制品和运行环境

1. 从固定来源取得 ONNX、tokenizer 和 config，保存到 `storage/cognitive-models/minilm-nli-v1`。
2. 在后端 Conda/venv 环境安装并锁定 `onnxruntime`、`tokenizers`、`numpy` 版本。
3. 运行文件大小、SHA-256、config 标签映射和路径越界校验。
4. 记录安装制品清单和哈希，不把模型文件混入业务数据或 `.env`。
5. 测量单次推理时间、峰值内存、并发数和超时；保留服务器 CPU 预算，不能影响 MemoryAgent worker。

关闭条件：模型只从固定目录读取；依赖可导入；校验失败时明确返回 unavailable；CPU 推理在资源预算内完成。

### P0：发布审核

1. 准备中文情绪识别基准集和受限语义基准集。
2. 分别评估情绪误报/漏报、蕴含/矛盾判断、不同长度和中英文混合输入。
3. 完成证据门禁和许可证审核。
4. 生成 `validation-report.json`，至少包含：
   - 固定模型指纹；
   - 中文基准结果；
   - `independentChineseBenchmark=true`；
   - `evidenceGateReview=true`；
   - `licenseReview=true`；
   - 审核人和审核时间。
5. 生成与报告哈希绑定的 `release.json`，状态为 `approved` 后才能调用 `published_model()`。

没有批准发布文件时，系统只能保持 candidate/unavailable，不得静默启用模型。

### P1：情绪识别复用

1. 将模型制品接入现有情绪信号路径。
2. 保留固定假设句、概率门槛和输入 512 token 限制。
3. 对模型不可用、输入超限和输出异常分别记录可重试/不可重试原因。
4. 验证情绪信号的用户同意、保留、删除和隐私撤回链路。
5. 不把情绪分数直接展示给学生或作为业务权限判断。

### P1：受限语义识别适配器

1. 新增独立语义适配器，不修改情绪适配器的假设句和阈值。
2. 输入只来自已通过授权和确定性筛选的候选文本。
3. 输出固定为蕴含、中立、矛盾和受控分数，不允许模型生成业务内容。
4. 为不同任务单独保存阈值、版本和基准结果。
5. 对低置信、冲突和模型不可用统一返回 unresolved/partial，不能自动确认实体或关系。

### P1：Memory 搜索接入

当前 `search_memories` 仍以确定性过滤为主。若要消除 `semantic_index_unavailable`，需要单独实现：

1. 确定性候选筛选；
2. ONNX 语义重排或蕴含判断；
3. 每次请求的候选数量、CPU 时间和结果字节上限；
4. 按 `userId + userGeneration` 隔离缓存；
5. 结果携带 coverage、模型版本和证据版本；
6. 低覆盖或模型不可用时返回 `partial`，不得把空结果解释为不存在；
7. 幂等分页、撤权、删除代次和隐私擦除后的缓存失效。

该接入不会把 ONNX 变成 embedding 模型。如果需要高质量开放域向量召回，应另行评估 embedding 模型；不能直接把当前 NLI 模型当作向量数据库。

## 4. 资源与成本门槛

ONNX 不产生 DeepSeek API 按次费用，也不需要新增 API Key。成本主要是：

- 约 125MB 模型制品磁盘；
- `onnxruntime`、tokenizer 和 numpy 的环境空间；
- CPU 推理时间和运行时内存；
- 一次性下载、安装、基准评测和维护成本。

DeepSeek 继续承担 MemoryAgent 抽取。若把语义重排改为 DeepSeek 调用，则会增加 token 费用、网络延迟、并发限制和隐私传输，不能把它视为 ONNX 的等价替代。

## 5. 验收清单

### 模型基础

- [ ] 模型文件、tokenizer、config 已部署并通过哈希校验。
- [ ] `onnxruntime`、`tokenizers`、`numpy` 可在后端环境导入。
- [ ] 运行时只使用本地固定制品，不自动联网下载。
- [ ] CPU/内存/超时数据已记录。

### 情绪识别

- [ ] 中文基准通过，阈值和版本有记录。
- [ ] 模型不可用、输入超限和异常输出有明确降级。
- [ ] 用户同意、删除和隐私撤回有效。

### 受限语义识别

- [ ] 蕴含、矛盾和低置信样本有独立基准。
- [ ] 语义结果不会绕过来源授权、实体身份或提交校验。
- [ ] 结果包含模型版本、coverage 和证据版本。

### Memory 搜索

- [ ] 确定性候选与 ONNX 重排边界已实现。
- [ ] 跨用户隔离、分页、撤权、删除代次和缓存失效通过。
- [ ] partial/unavailable 不会被伪装成 no result 或 no change。
- [ ] 真实数据验证至少覆盖一名用户、两类记忆、歧义和撤权。

## 6. 当前决策

当前采用以下默认决策：

1. ONNX 同时服务情绪识别和受限语义判断，但使用不同适配器、阈值和基准。
2. DeepSeek 继续服务 MemoryAgent 复杂抽取，不承担本地模型的直接替代职责。
3. 全局 Memory 语义搜索在完成 P1 接入前继续使用确定性检索和 `partial` 降级。
4. 是否提供完整开放域 embedding 召回，留到 ONNX 受限语义接入完成后单独评估。
