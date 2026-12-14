# 答题卡第一阶段 · 教师题稿与显示条件 V1

本阶段提供本地解析、规则校验、前后端模拟预览和 V3 试算。教师页面、发布接口、学生运行时、数据库及原有条件逻辑均未接入。全部例子使用模拟值，不调用模型。

## 教师怎么写

[完整可运行的三题示例](../examples/answer-sheet-v1.txt)依赖上游信息表“学籍登记”的文本字段“专业”。以下两题可以独立解析。

```text
答题卡：数据结构小测
题目 q1：
类型：单选题
题干：栈是否遵循后进先出原则？
A：是
B：否
答案：A

question q2 multiple_choice:
prompt: 下列哪些是栈的基本操作？
A：入栈
B：出栈
C：排序
answer: A, B

显示规则：
当 q1 选择“是”时，显示 q2
```

末行可以等价地改为 `show q2 when q1 == A`，或 `show q2 when q1 == "是"`。一题只有一条显示规则。更复杂的例子如下。

```text
当（q1 选择“是”或 学籍登记.专业 属于 [“软件工程”, “网络工程”]）且 q2 已作答时，显示 q3
show q3 when (q1 == A or form["学籍登记"]["专业"] in ["软件工程", "网络工程"]) and q2 is_answered
```

这两行互为替代。拆分多个判断时，同一层只用一种连接词。需要混合「且」「或」时用括号标清分组。自由描述、缺少标准答案、无法确定来源或未知题型都会报错。题目错误定位到声明行或属性行，规则错误定位到规则行，解析失败不会产生可执行的半份题稿。

## 题稿格式

- 首个非空行写 `答题卡：标题`。第一题前可声明一次 `计分：百分均分`（默认）或 `计分：按题分值`。
- 以 `题目 q1：` 和 `类型：单选题` 两行声明，亦可写成 `question q1 single_choice:`。另有多选题 `multiple_choice` 和填空题 `fill_blank`。题目标识以英文字母开头，后续可用英文字母、数字、下划线、连字符，总长至多 64，区分大小写。顺序由题目声明决定。
- 每题必有题干（`题干` 或 `prompt`）和标准答案（`答案`、`标准答案` 或 `answer`）。首版可见题全部必答，允许显式写 `必答：是`。按题分值模式每题需写 `分值` 或 `points`，范围为 1 到 999999 的整数。百分均分模式禁止另写单题分值。
- 选择题至少两个选项，一行一个大写字母 A 至 Z 作为代号。可加 `选项：` 标题。标准答案只写代号。多选用中英文逗号分隔，顺序无关，整组完全匹配才得分。填空使用 V3 单个 Markdown 精确匹配，支持多行 `答案：` 声明不同可接受答案，按现有评分器去除首尾空白后区分大小写。
- 中英文冒号均可。题干、选项、填空答案需要多行时，在冒号后写 `|`，正文每行至少缩进两个半角空格，保留额外缩进、内部空行和代码块。下一个无缩进的非空行结束正文。题图遵循现有上传资源限制。
- 显示规则一行一条，可加 `显示规则：` 标题。题稿至多 100000 字，单条规则至多 8192 字、2304 个词法单元。英文关键字小写。中文引号支持 “…” 和 「…」，英文双引号按 JSON 字符串解码。

## 条件语法与来源

```text
规则   = "当" 条件 "时，显示" 目标 | "show" 目标 "when" 条件
条件   = 项 { 且 项 } | 项 { 或 项 }
项     = "(" 条件 ")" | 来源 存在判断 | 来源 比较 值 | 来源 属于 "[" 值 { "," 值 } "]"
来源   = 前题ID | 表名.字段名 | form["表名"]["字段名"]
值     = 引号文字 | 选项代号
且     = 且 | 并且 | and
或     = 或 | 或者 | or
```

| 来源 | 支持的判断，另均可检查是否已填或为空 |
| --- | --- |
| 前序单选题、表单单选 | 等于、选择、==，不等于、!=，属于、in |
| 前序多选题、表单复选 | 选择、包含、contains，不包含、not_contains |
| 信息表文本及多行文本 | 等于、==，不等于、!=，属于、in，包含、contains，不包含、not_contains |
| 前序精确填空 | 仅允许检查是否已填或为空 |

存在判断使用 `已作答`、`已填写`、`is_answered` 或 `为空`、`is_empty`，不带值。文本比较只接受引号文字。选择项用裸代号精确引用 ID，带引号时按唯一的选项原文匹配。单选的“选择”表示相等，多选的“选择”表示包含。启用“其他”时只比较 `other` 选项，忽略补充文字。

调用方提供当前节点可用、已授权的上游表单定义。简写只适合简单名称，名称含标点或运算符时用 `form["…"]["…"]`。名称组合必须唯一。解析后只使用节点、字段、题目和选项的稳定 ID。改名不影响已绑定的树，删除、调序、改变类型或选项后必须重新校验。重新解析原稿时，已变更的名称需重新确认。旧字符串字段先规范化为 `legacy-N`，样例值也按此 ID 提供。教师只用模拟样例，不能读取受保护的学生原文。第一阶段不连接上游数据查询、记忆、AI 或学生提交。

## 条件树与执行约定

题稿版本 `manuscript_version=1`、显示协议 `conditionVersion=1` 和题目评分协议 `schemaVersion="3.0"` 分别管理。以下是三题示例的绑定结果。

```json
{
  "conditionVersion": 1,
  "visibleWhen": {
    "q2": {
      "source": {
        "kind": "question",
        "questionId": "q1"
      },
      "operator": "equals",
      "value": "A"
    },
    "q3": {
      "all": [
        {
          "source": {
            "kind": "question",
            "questionId": "q2"
          },
          "operator": "contains",
          "value": "B"
        },
        {
          "source": {
            "kind": "form_field",
            "nodeId": "enrol",
            "fieldId": "major"
          },
          "operator": "in",
          "value": [
            "软件工程",
            "网络工程"
          ]
        }
      ]
    }
  }
}
```

- `visibleWhen` 的键是显示目标。值只能为单个比较、非空 `all` 或非空 `any`。每棵树最多四层逻辑组、32 个比较。只可引用前序题目和目录内表单字段。至少一道题始终显示。拒绝额外属性、旧版表达式、混合协议和未知版本。
- 比较符为 `equals`、`not_equals`、`contains`、`not_contains`、`in`、`is_answered`、`is_empty`。前四者使用字符串，`in` 使用 1 至 32 个不重复字符串，存在判断禁止带值。单值 1 至 500 字。文本比较先统一为 LF、NFC，去掉 ECMAScript 首尾空白，保留大小写和内部空白。多选按选项 ID 集合判断成员，文本按子串判断。
- 先用 [Python 校验器](../../backend/app/domain/answer_sheet_rules.py)绑定并复核语义。[前端预览](../../frontend/src/features/academic-flow/answerSheetRules.ts)仅接收已校验的树与规范化的题目和表单定义。两端使用[同一组输入与预期结果](../../backend/tests/fixtures/answer_sheet_rules_v1.json)。

| 来源状态 | 普通比较（含否定） | 已填 | 为空 |
| --- | --- | --- | --- |
| 有效非空 | 按操作符判断 | true | false |
| 可见题尚未填写，或已知空字符串、空选择 | unknown | false | true |
| 前题隐藏、无可用表单、字段缺失、格式不合法 | unknown | unknown | unknown |

`all` 有 false 即为 false，其余只要有 unknown 就是 unknown，全真才为 true。`any` 有 true 即为 true，其余只要有 unknown 就是 unknown，全假才为 false。只有 true 显示。未通过、无权读取或未提交的表单不传入 `approved_forms`。定义缺失属于配置错误，应停止校验。值缺失才按 unknown 判定。

按题序计算，每道无条件题也记为 true。预览返回 `states`、`visibleIds` 和仅保留可见题的 `answers`。每次改选后使用返回的答案继续编辑，隐藏题的旧值立即失效，重新显示时从空开始。原始输入不被修改。可见答案仍需提交校验。

## 试算与后续接入

[解析器](../../backend/app/domain/answer_sheet_authoring.py)产出教师私有的 `TeacherDraft`，其中 `lines`、`rule_lines` 用于定位。原稿与 `grading_key` 仅属于教师私有数据。不能直接序列化草稿下发学生，也不能把原稿插进公开节点。`question_config()` 仅提供校验和试算用的无条件 V3 题目投影，其中次数和反馈取本地示例默认值，不可单独发布。

`preview_grade` 将可见题、对应标准答案和作答同时传入现有 V3 评分器。隐藏题免答且不计入分母。百分均分按可见题精确均分后汇总到两位小数。按题分值模式只汇总可见题分值。以下片段可在 backend 目录的项目 Python 环境中运行。

```python
from pathlib import Path
import json
from app.domain.answer_sheet_authoring import parse_manuscript

fixture = json.loads(Path("tests/fixtures/answer_sheet_rules_v1.json").read_text(encoding="utf8"))
text = Path("../docs/examples/answer-sheet-v1.txt").read_text(encoding="utf8")
draft = parse_manuscript(text, upstream_forms=fixture["forms"])
case = fixture["cases"][0]
result = draft.preview_grade(case["answers"], upstream_forms=fixture["forms"], approved_forms=case["approved"])
print(result["score"], result["maxScore"])
```

预期三题全对得 100 分。第三题改答 1 得 66.67 分。撤去模拟表单后第三题隐藏，前两题全对得 100 分。

第二阶段接入后端时，须统一校验、暂存、提交、查看和导出的可见性，重点回归无条件前题、连续依赖及改选。按[现有答题卡设计](../07_answer_sheet_node_design.md)冻结题目和规则，固定正式提交时可见集合或等价来源快照，查看或导出按当前标准答案重算，不写成绩表，不修改进度。不信任客户端提交的可见集合或分数。旧条件保持原逻辑，迁移须显式确认。教师编辑器、自由描述生成和存量迁移分别留至后续阶段。
