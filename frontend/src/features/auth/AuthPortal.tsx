import { useState, type FormEvent } from "react";

import { BrandGraph } from "../brand/BrandGraph";
import { AccountHistoryPicker } from "./AccountHistoryPicker";
import { useLoginIntro } from "./LoginIntro";
import { authApi, type AuthIdentity, type AuthRole } from "./authApi";
import {
  forgetRememberedAccount,
  getRememberedAccounts,
  rememberLoginAccount,
  type RememberedLoginAccount,
} from "./rememberedAccount";

type AuthForm = {
  confirm: string;
  identifier: string;
  name: string;
  password: string;
};

const EMPTY_AUTH_FORM: AuthForm = { confirm: "", identifier: "", name: "", password: "" };

export function AuthPortal({
  mode,
  notice = "",
  onAuthenticated,
  onNavigate,
  role,
}: {
  mode: "login" | "register";
  notice?: string;
  onAuthenticated: (role: AuthRole, identity: AuthIdentity) => void;
  onNavigate: (mode: "forgot" | "login" | "register", role: AuthRole) => void;
  role: AuthRole;
}) {
  // 开场只在登录页播一次；注册/找回密码直接进表单。
  const intro = useLoginIntro(mode === "login");
  const [form, setForm] = useState<AuthForm>(EMPTY_AUTH_FORM);
  const [accountHistory, setAccountHistory] = useState<RememberedLoginAccount[]>(() =>
    mode === "login" ? getRememberedAccounts(window.localStorage, role) : [],
  );
  const [historyAnchor, setHistoryAnchor] = useState<"identifier" | "name" | null>(null);
  const [error, setError] = useState("");
  const [submitting, setSubmitting] = useState(false);
  // 登录页先只给两个按钮；选好身份才展开对应的表单卡片。
  const [chosen, setChosen] = useState(mode !== "login");
  const fieldPrefix = `${role}-${mode}`;
  const minimumPasswordLength = role === "student" && mode === "login" ? 3 : 8;
  const identifierIsValid = role === "teacher"
    ? /^\d{5}$/.test(form.identifier.trim())
    : form.identifier.trim().length > 0;
  const credentialsAreValid = form.name.trim().length > 0
    && identifierIsValid
    && form.password.length >= minimumPasswordLength;
  const formIsValid = credentialsAreValid
    && (mode === "login" || form.password === form.confirm);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setError("");
    if (!credentialsAreValid) {
      setError(
        `请填写姓名、${role === "teacher" ? "5 位数字工号" : "学号"}和至少 ${minimumPasswordLength} 位密码`,
      );
      return;
    }
    if (mode === "register" && form.password !== form.confirm) {
      setError("两次输入的密码不一致");
      return;
    }
    setSubmitting(true);
    try {
      const credentials = {
        identifier: form.identifier.trim(),
        name: form.name.trim(),
        password: form.password,
      };
      const identity =
        mode === "register"
          ? await authApi.registerStudent(credentials)
          : await authApi.login(role, credentials);
      if (mode === "login") {
        rememberLoginAccount(window.localStorage, role, {
          identifier: credentials.identifier,
          name: credentials.name,
        });
      }
      onAuthenticated(role, identity);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "认证失败");
    } finally {
      setSubmitting(false);
    }
  };

  const selectRememberedAccount = (account: RememberedLoginAccount) => {
    setForm((current) => ({
      ...current,
      identifier: account.identifier,
      name: account.name,
    }));
    setHistoryAnchor(null);
  };

  const forgetAccount = (identifier: string) => {
    forgetRememberedAccount(window.localStorage, role, identifier);
    const nextHistory = getRememberedAccounts(window.localStorage, role);
    setAccountHistory(nextHistory);
    if (nextHistory.length === 0) setHistoryAnchor(null);
  };

  const accountPicker = accountHistory.length > 0 ? (
    <AccountHistoryPicker
      accounts={accountHistory}
      identifierLabel={role === "teacher" ? "工号" : "学号"}
      onForget={forgetAccount}
      onSelect={selectRememberedAccount}
    />
  ) : null;

  return (
    <main className={`role-auth-page is-immersive is-intro-${intro.phase}`}>
      <section className="role-auth-brand">
        <BrandGraph
          centerXRef={intro.centerXRef}
          className="role-auth-brand-graph"
          onReady={intro.start}
        />
      </section>
      {/* 开场期间浮在屏幕正中的字：随图谱落定出现，卡片滑入后退场 */}
      {intro.phase === "settle" || intro.phase === "enter" ? (
        <div className="login-intro-wordmark" aria-hidden="true">
          {"MOYIN".split("").map((letter, index) => (
            <span
              key={`${letter}-${index}`}
              className="login-intro-letter"
              style={{ ["--i" as string]: index }}
            >
              {letter}
            </span>
          ))}
        </div>
      ) : null}
      {intro.phase !== "ready" ? (
        <p className="login-intro-hint">轻点任意位置继续</p>
      ) : null}
      <section className="role-auth-main">
        {mode === "login" && !chosen ? (
          <div className="role-auth-chooser">
            <div className="auth-role-switch" role="group" aria-label="选择登录身份">
              <button
                aria-pressed={role === "student"}
                className="auth-role-login"
                onClick={() => {
                  setChosen(true);
                  if (role !== "student") onNavigate("login", "student");
                }}
                type="button"
              >
                学生登录
                <span aria-hidden="true">→</span>
              </button>
              <button
                aria-pressed={role === "teacher"}
                className="auth-role-login"
                onClick={() => {
                  setChosen(true);
                  if (role !== "teacher") onNavigate("login", "teacher");
                }}
                type="button"
              >
                教师登录
                <span aria-hidden="true">→</span>
              </button>
            </div>
          </div>
        ) : (
        <div className="role-auth-card">
          <form
            className="role-auth-form"
            autoComplete={mode === "login" ? "off" : "on"}
            id={`${fieldPrefix}-auth-form`}
            name={`${fieldPrefix}-auth-form`}
            onSubmit={submit}
          >
            <header className="role-auth-form-header">
              <h2>{role === "teacher" ? "发布者" : "用户"}{mode === "register" ? "注册" : "登录"}</h2>
              <p>{role === "teacher" ? "进入流程设计与管理工作台" : "查看并继续个人填写流程"}</p>
            </header>
            <div
              className="account-history-control"
              onBlur={(event) => {
                if (!event.currentTarget.contains(event.relatedTarget)) setHistoryAnchor(null);
              }}
            >
              <label htmlFor={`${fieldPrefix}-name`}>
                <span>姓名</span>
                <input
                  autoComplete="off"
                  id={`${fieldPrefix}-name`}
                  name="account-name"
                  onFocus={() => setHistoryAnchor("name")}
                  required
                  value={form.name}
                  onChange={(event) => setForm({ ...form, name: event.target.value })}
                />
              </label>
              {historyAnchor === "name" ? accountPicker : null}
            </div>
            <div
              className="account-history-control"
              onBlur={(event) => {
                if (!event.currentTarget.contains(event.relatedTarget)) setHistoryAnchor(null);
              }}
            >
              <label htmlFor={`${fieldPrefix}-username`}>
                <span>{role === "teacher" ? "工号" : "学号"}</span>
                <input
                  autoCapitalize="none"
                  autoComplete="off"
                  id={`${fieldPrefix}-username`}
                  inputMode={role === "teacher" ? "numeric" : undefined}
                  maxLength={role === "teacher" ? 5 : undefined}
                  name="account-identifier"
                  onFocus={() => setHistoryAnchor("identifier")}
                  pattern={role === "teacher" ? "[0-9]{5}" : undefined}
                  required
                  spellCheck={false}
                  value={form.identifier}
                  onChange={(event) => setForm({ ...form, identifier: event.target.value })}
                />
              </label>
              {historyAnchor === "identifier" ? accountPicker : null}
            </div>
            <label htmlFor={`${fieldPrefix}-password`}>
              <span>密码</span>
              <input
                autoComplete={mode === "register" ? "new-password" : "off"}
                id={`${fieldPrefix}-password`}
                name={mode === "register" ? "new-password" : "account-secret"}
                required
                type="password"
                value={form.password}
                onChange={(event) => setForm({ ...form, password: event.target.value })}
              />
            </label>
            {mode === "register" ? (
              <label htmlFor={`${fieldPrefix}-password-confirmation`}>
                <span>确认密码</span>
                <input
                  autoComplete="new-password"
                  id={`${fieldPrefix}-password-confirmation`}
                  name="password-confirmation"
                  required
                  type="password"
                  value={form.confirm}
                  onChange={(event) => setForm({ ...form, confirm: event.target.value })}
                />
              </label>
            ) : null}
            {notice ? <p className="role-auth-notice">{notice}</p> : null}
            <p className="role-auth-error" role="alert">{error}</p>
            <button
              className="primary-action role-auth-submit"
              disabled={!formIsValid || submitting}
              type="submit"
            >
              {submitting ? "处理中" : mode === "register" ? "注册并进入" : "登录"}
            </button>
            <div className="role-auth-links">
              {role === "student" ? (
                <button type="button" onClick={() => onNavigate(mode === "login" ? "register" : "login", role)}>
                  {mode === "login" ? "注册用户账户" : "已有账户，返回登录"}
                </button>
              ) : null}
              {mode === "login" ? (
                <button type="button" onClick={() => onNavigate("forgot", role)}>忘记密码</button>
              ) : null}
            </div>
            {mode === "login" && chosen ? (
              <footer className="auth-role-switch" role="group" aria-label="切换登录身份">
                <button
                  aria-pressed={role === "student"}
                  className="auth-role-login"
                  onClick={() => {
                    if (role === "student") return;
                    setChosen(false);
                    onNavigate("login", "student");
                  }}
                  type="button"
                >
                  学生登录
                  <span aria-hidden="true">→</span>
                </button>
                <button
                  aria-pressed={role === "teacher"}
                  className="auth-role-login"
                  onClick={() => {
                    if (role === "teacher") return;
                    setChosen(false);
                    onNavigate("login", "teacher");
                  }}
                  type="button"
                >
                  教师登录
                  <span aria-hidden="true">→</span>
                </button>
              </footer>
            ) : null}
          </form>
        </div>
        )}
      </section>
    </main>
  );
}

export function ForgotPasswordPlaceholder({
  onBack,
  role,
}: {
  onBack: () => void;
  role: AuthRole;
}) {
  return (
    <main className="forgot-placeholder-page">
      <section>
        <span className="oa-brand-mark">OA</span>
        <p>{role === "teacher" ? "发布者账户" : "用户账户"}</p>
        <h1>密码找回功能待开发</h1>
        <div>当前暂不支持在线重置密码，请联系系统管理员处理。</div>
        <button className="primary-action" onClick={onBack}>返回登录</button>
      </section>
    </main>
  );
}
