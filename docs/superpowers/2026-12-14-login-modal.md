# 登录表单 Modal

## 目标

首屏学生、教师入口打开各自的登录表单弹窗；右上角关闭返回身份选择。Esc 和点击遮罩沿用 HeroUI 默认 dismiss 行为。表单注册、忘记密码、身份切换继续使用既有导航和认证 API。

## 实现

按官方 Modal 文档采用受控 `Modal.Backdrop`、`Modal.Container`、`Modal.Dialog`、`Modal.CloseTrigger`、`Modal.Header`、`Modal.Heading` 和 `Modal.Body`。弹窗状态本地控制；跨登录身份跳转时用 sessionStorage 传递一次待打开状态，路由和会话重置语义保持不变。表单本身只在 Modal 中呈现，注册页保持原有布局。登录成功仍通过既有 completeAuthentication 流程。

HeroUI v3.2.9 peer 要求 React 19，因此同步升级 React 和类型包。项目内多选组件的 peer 范围扩展支持 React 19。通过选择性样式导入仅加载 Tailwind 主题/工具类、HeroUI 主题变量和 Modal/CloseButton 样式，避免引入其他组件样式。弹窗仅使用文档列出的组件部件/props、Tailwind 类和 HeroUI 主题色变量。

## 验收范围

依赖树和生产构建检查，业务路径人工审计。不改认证 API、用户凭据处理或后端。
