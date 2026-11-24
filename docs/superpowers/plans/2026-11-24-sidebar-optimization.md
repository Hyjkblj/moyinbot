# 学生端与教师端侧边栏优化实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 在保留墨印现有蓝白风格和业务导航语义的前提下，为学生端和教师端加入可收起的桌面侧栏、移动端抽屉、统一选中态和可访问焦点管理。

**Architecture:** 抽取一个轻量 `WorkspaceSidebar` 壳，只管理品牌区、折叠按钮、移动端遮罩、关闭动作和状态；业务页面继续提供自己的 action/nav 内容。学生端保留 `tablist`、roving tabindex 与面板关联，教师端保留原生 button 导航和现有 900px 顶部布局。宽度动画使用 CSS，遵守 `prefers-reduced-motion`，不引入 Motion、Lucide 或路由依赖。

**Tech Stack:** React 18、TypeScript、Vite、现有自绘 SVG 图标和 CSS。

**Spec:** `docs/superpowers/specs/2026-11-24-sidebar-optimization-design.md`。

## Global Constraints

- 保留教师三项业务入口：教务流程、流程模板、OSS 云盘，以及新建、上传和账号菜单。
- 保留学生四项入口：我的流程、任务表现、学习表现分析、个人时间线，以及现有 tab 语义。
- 不改变 API、路由、权限、数据请求和页面主体内容。
- 桌面折叠状态只改变侧栏呈现，不卸载导航或 tab panel。
- 侧栏图标按钮保持至少 44px 命中尺寸；收起状态必须有 `aria-label` 和 `title`。
- 动画使用 CSS transition，减少动态效果时关闭；移动端焦点返回触发按钮。
- 保留教师端 761–900px 顶部布局；760px 以下统一使用手机抽屉。

## Review Focus

- 学生 tab 关联不丢失：折叠与移动抽屉切换后 `aria-selected`、`aria-controls`、`tabIndex` 保持正确。
- 教师当前入口一致：三个页面的 active class 与 `aria-current` 由页面显式传入，不再由共享 CSS 猜测。
- 移动端抽屉可关闭：遮罩、Escape、关闭按钮和焦点回到触发器。
- 折叠状态不挤压业务 action：新建、上传在收起时仍有可识别的 icon/label。
- 减少动画和窄屏布局：无横向溢出，页面主体不被固定侧栏遮挡。

### Task 1: 导航状态纯函数与测试

**Files:**
- Create: `frontend/src/features/home/workspaceSidebarLogic.ts`
- Test: `frontend/tests/workspaceSidebar.test.ts`

- [x] 添加 `resolveSidebarItemState(activeKey, itemKey)` 和 `getSidebarTabIndex(activeKey, itemKey)` 的定向测试。
- [x] 实现纯函数，并验证教师 active/aria-current 与学生 roving tabindex 的边界。

### Task 2: 共享侧栏壳

**Files:**
- Create: `frontend/src/features/home/WorkspaceSidebar.tsx`
- Create: `frontend/src/features/home/workspaceSidebar.css`
- Create: `frontend/src/features/home/SidebarActionIcon.tsx`
- Modify: `frontend/src/main.tsx`

- [x] 实现 `WorkspaceSidebarProvider`、`WorkspaceSidebar`、`WorkspaceSidebarTrigger` 与壳内关闭按钮。
- [x] 提供桌面折叠、移动抽屉、遮罩、Escape、焦点恢复和减少动画支持。
- [x] 添加 scoped CSS，避免覆盖既有 `.drive-sidebar` 教师/学生布局规则。

### Task 3: 学生端接入

**Files:**
- Modify: `frontend/src/features/auth/StudentAccountPage.tsx`
- 学生适配样式集中于 scoped `workspaceSidebar.css`，原 `studentAccount.css` 保持。

- [x] 用共享壳包裹学生页面，桌面侧栏增加折叠 trigger，移动端增加 drawer trigger/close。
- [x] 保留 tablist 语义和四项入口；收起时只隐藏视觉文字，不删除可访问名称。

### Task 4: 教师端接入与活动态统一

**Files:**
- Modify: `frontend/src/features/home/HomeView.tsx`
- Modify: `frontend/src/features/home/OssMaterialLibraryView.tsx`
- Modify: `frontend/src/features/academic-flow/WorkflowTemplatesPage.tsx`
- Modify: `frontend/src/features/home/PersonalDriveUploadButton.tsx`

- [x] 三个页面接入共享壳，显式传入当前导航项，统一 `className` 和 `aria-current`。
- [x] 给新建、上传和导航文字加 label wrapper，保证收起状态可通过 tooltip/title 识别。
- [x] 保留教师中间宽度顶部导航；手机统一抽屉，普通关闭恢复 trigger，新建交接焦点给输入框。

### Task 5: 验证与记录

**Files:**
- Modify: `MEMORY.md`

- [x] 运行前端定向测试、TypeScript/生产构建和 `git diff --check`。
- [x] 检查 1600px、768px、390px 三种尺寸，确认无横向溢出与键盘焦点丢失。
- [x] 统一 `bash deploy/run_dev.sh` 本地启动，健康页、学生页、教师入口均返回 200。
- [x] 仅将本任务文件纳入完成检查点；保留并行文档和 frontend-dist。

## 执行与验证记录

- 前检查点 `1ab204d`；按仓库当前分支实施，没有新增依赖、API 或业务写入。
- 初次构建发现 Windows 对同名 `WorkspaceSidebar.tsx` / `workspaceSidebar.ts` 的解析冲突，纯逻辑模块改名为 `workspaceSidebarLogic.ts`；React 18 不声明 `inert` JSX 属性，通过原生 DOM property 设置以兼容现有类型。
- 两项 Node 定向测试通过。初始测试因模块尚未创建及 Node ESM 扩展名缺失报错，修正为 `.ts` 导入后通过，不将导入错误记作业务断言红灯。
- 最终 TypeScript/生产构建通过（732 模块）；仅既有主 bundle 大小提醒。最终差异空白检查通过。
- `../outputs/sidebar-optimization-20261124/` 保留实际 React 组件+明确合成数据的独立预览、截图、`verify_ui.py` 和 `verification.json`。学生中心与教师教务/模板/OSS 四页×1600/768/390 共12视图无横向溢出，桌面收起/刷新保持、抽屉Tab循环/Escape/遮罩返回焦点、学生箭头tab与点击关闭、减少动画均通过。
- 审查发现并修复：手机新建后RAF焦点抢夺（新建关闭不恢复触发器）、上传失败被隐藏（上传期间保留抽屉，成功才关闭）、记忆桌面收起后手机操作区收窄（恢复stretch与padding）。真实NameDialog自动焦点和101MB文件错误可见性通过；背景inert启用/恢复与跨断点焦点保持已实现。最终同一审查代理源码和6张截图复核通过，无必改项。
- 浏览器沙箱连接被重置，按权限流程使用批准的沙箱外本地headless检查，仅合成数据；未使用浏览器插件操作真实账号。临时独立Chrome profile已清理，截图和报告保留。
- 统一启动初次在沙箱内WSL被拒，批准的同一 `bash deploy/run_dev.sh` 成功启动；后端PID52636，9000健康/6173学生/教师入口均200。未新起AstrBot、调用第三方模型、发消息、推送或部署服务器。
