# 学生端与教师端侧边栏优化实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 在保留墨印现有蓝白风格和业务导航语义的前提下，为学生端和教师端加入可收起的桌面侧栏、移动端抽屉、统一选中态和可访问焦点管理。

**Architecture:** 抽取一个轻量 `WorkspaceSidebar` 壳，只管理品牌区、折叠按钮、移动端遮罩、关闭动作和状态；业务页面继续提供自己的 action/nav 内容。学生端保留 `tablist`、roving tabindex 与面板关联，教师端保留原生 button 导航和现有 900px 顶部布局。宽度动画使用 CSS，遵守 `prefers-reduced-motion`，不引入 Motion、Lucide 或路由依赖。

**Tech Stack:** React 18、TypeScript、Vite、现有自绘 SVG 图标和 CSS。

**Spec:** 用户已确认“沿用现有蓝白风格，移植示例中的交互”。示例代码仅作为交互参考，不直接引入其 Next/Tailwind/第三方依赖。

## Global Constraints

- 保留教师三项业务入口：教务流程、流程模板、OSS 云盘，以及新建、上传和账号菜单。
- 保留学生四项入口：我的流程、任务表现、学习表现分析、个人时间线，以及现有 tab 语义。
- 不改变 API、路由、权限、数据请求和页面主体内容。
- 桌面折叠状态只改变侧栏呈现，不卸载导航或 tab panel。
- 侧栏图标按钮保持至少 44px 命中尺寸；收起状态必须有 `aria-label` 和 `title`。
- 动画使用 CSS transition，减少动态效果时关闭；移动端焦点返回触发按钮。
- 保留教师端在 900px 以下顶部布局，不把教师侧栏强制改为学生式固定 rail。

## Review Focus

- 学生 tab 关联不丢失：折叠与移动抽屉切换后 `aria-selected`、`aria-controls`、`tabIndex` 保持正确。
- 教师当前入口一致：三个页面的 active class 与 `aria-current` 由页面显式传入，不再由共享 CSS 猜测。
- 移动端抽屉可关闭：遮罩、Escape、关闭按钮和焦点回到触发器。
- 折叠状态不挤压业务 action：新建、上传在收起时仍有可识别的 icon/label。
- 减少动画和窄屏布局：无横向溢出，页面主体不被固定侧栏遮挡。

### Task 1: 导航状态纯函数与测试

**Files:**
- Create: `frontend/src/features/home/workspaceSidebar.ts`
- Test: `frontend/tests/workspaceSidebar.test.ts`

- [ ] 添加 `resolveSidebarItemState(activeKey, itemKey)` 和 `getSidebarTabIndex(activeKey, itemKey)` 的失败测试。
- [ ] 实现纯函数，并验证教师 active/aria-current 与学生 roving tabindex 的边界。

### Task 2: 共享侧栏壳

**Files:**
- Create: `frontend/src/features/home/WorkspaceSidebar.tsx`
- Modify: `frontend/src/styles.css`

- [ ] 实现 `WorkspaceSidebarProvider`、`WorkspaceSidebar`、`WorkspaceSidebarTrigger`、`WorkspaceSidebarClose`。
- [ ] 提供桌面折叠、移动抽屉、遮罩、Escape、焦点恢复和减少动画支持。
- [ ] 添加 scoped CSS，避免覆盖既有 `.drive-sidebar` 教师/学生布局规则。

### Task 3: 学生端接入

**Files:**
- Modify: `frontend/src/features/auth/StudentAccountPage.tsx`
- Modify: `frontend/src/features/auth/studentAccount.css`

- [ ] 用共享壳包裹学生页面，桌面侧栏增加折叠 trigger，移动端增加 drawer trigger/close。
- [ ] 保留 tablist 语义和四项入口；收起时只隐藏视觉文字，不删除可访问名称。

### Task 4: 教师端接入与活动态统一

**Files:**
- Modify: `frontend/src/features/home/HomeView.tsx`
- Modify: `frontend/src/features/home/OssMaterialLibraryView.tsx`
- Modify: `frontend/src/features/academic-flow/WorkflowTemplatesPage.tsx`
- Modify: `frontend/src/features/home/PersonalDriveUploadButton.tsx`

- [ ] 三个页面接入共享壳，显式传入当前导航项，统一 `className` 和 `aria-current`。
- [ ] 给新建、上传和导航文字加 label wrapper，保证收起状态可通过 tooltip/title 识别。
- [ ] 保留教师移动端顶部导航行为，确保菜单关闭后焦点回到 trigger。

### Task 5: 验证与记录

**Files:**
- Modify: `MEMORY.md`

- [ ] 运行前端定向测试、TypeScript/生产构建和 `git diff --check`。
- [ ] 检查 1600px、768px、390px 三种尺寸，确认无横向溢出与键盘焦点丢失。
- [ ] 统一 `bash deploy/run_dev.sh` 本地重启，检查健康页和学生页 HTTP 状态。
- [ ] 只提交本任务文件，保留并行文档和 frontend-dist 改动。
