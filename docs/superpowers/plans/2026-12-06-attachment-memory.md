# 非 PDF 附件记忆抽取实施计划

依据：[附件设计](../../memory-agent-attachment-extraction-design-2026-12-06.md)。2026-12-06 用户确定先接入其他格式，PDF 延后。

## 约束与实施决策

- 在当前分支实施，保留已有文档生成和预填的未提交修改；检查点 `3bca4b3`。
- Core 工具和抽取编排继续使用 TypeScript；复用 Python 宿主文件解析、存储及来源授权。
- 本期支持 DOCX、XLSX、XLS、MD/Markdown、CSV、TSV、TXT；生产附件抽取明确排除 PDF，现有独立 PDF 工具不删除。
- 使用 JSON owner 的 JSON 快照和 JSONL journal 保存片段证据，不额外复制整个文件进 Session。
- 开发过程只审阅，完成后集中执行定向测试和构建。遵循用户已授权直接实施及少量校验的要求。

## 任务

- [x] 扩展 `memory_document_parser.py` 和新增文本/XLS 适配：行定位、编码、可见单元格、编号和公式边界；声明 xlrd 固定依赖。
- [x] 新增 `memory_document_sources.py`：当前通过状态、文件版本和片段证据复核，授权解析请求、JSON owner 证据签发与读取。
- [x] 扩展 `memory_agent_queries.py` / `memory_agent_operations.py`：过滤旧退回内容，解析片段引用，提交时复核原文依据及业务资格。
- [x] 通过固定本地 gateway 将 `inspect_document` / `read_evidence` 加入 TS 抽取作业；共享工具预算与授权引用，禁止任意路径和 PDF。
- [x] 扩展 `memory_consistency_sources.py` 和填写来源资格：附件事实用于后续语义预填和审核，显示文件位置。
- [x] 集中验证主要格式、附件→记忆→预填/审核、退回与替换、未读取引用拒绝；构建并更新限定范围的运行产物。
- [x] 更新说明与本地记忆、启动开发服务；本轮不部署服务器。

## 进度

18 项 Python 定向检查通过，含实际 JSON owner IPC。57 项 TS 工具检查、Core 构建和测试类型检查通过。专门审阅后修复 Markdown 代码块标题误分类及附件非类型化内容绕过来源核验两项问题。开发服务已启动，健康接口与学生入口返回 200。

首版边界：仍为有界单作业，按分页读取并记录覆盖范围；没有实施按附件拆分的额外子作业和跨作业自动续跑。超过预算保留 partial。独立来源证据组的合并/替代关系沿用后续设计。真实模型/OSS 与线上业务验收未执行。
