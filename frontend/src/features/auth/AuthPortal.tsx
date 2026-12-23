import { useRef, useState } from "react";
import { Modal } from "@heroui/react";
import { DialogCloseIcon } from "../../components/ui/DialogCloseButton";

import { BrandGraph } from "../brand/BrandGraph";
import { AccountHistoryPicker, type SavedLoginAccount } from "./AccountHistoryPicker";
import { useLoginIntro } from "./LoginIntro";
import "./loginIntro.css";
import { authApi, AuthApiError, type AccountCandidate, type AccountSession, type AuthIdentity, type AuthRole } from "./authApi";
import {
  forgetRememberedAccount,
  getRememberedAccounts,
  rememberLoginAccount,
} from "./rememberedAccount";

type AuthForm = {
  confirm: string;
  identifier: string;
  name: string;
  password: string;
};

const EMPTY_AUTH_FORM: AuthForm = { confirm: "", identifier: "", name: "", password: "" };

function loginHistory(preferred: AuthRole): SavedLoginAccount[] {
  const sources: AuthRole[] = [preferred, preferred === "student" ? "teacher" : "student"];
  return sources.flatMap(accountType => getRememberedAccounts(window.localStorage, accountType)
    .map(account => ({ ...account, accountType })));
}

export function AuthPortal({
  mode,
  notice = "",
  onAuthenticated,
  onNavigate,
  role,
}: {
  mode: "login" | "register";
  notice?: string;
  onAuthenticated: (role: AuthRole, identity: AuthIdentity | AccountSession) => void;
  onNavigate: (mode: "forgot" | "login" | "register", role: AuthRole) => void;
  role: AuthRole;
}) {
  // 开场只在登录页播一次；注册/找回密码直接进表单。
  const intro = useLoginIntro(mode === "login");
  const [form, setForm] = useState<AuthForm>(EMPTY_AUTH_FORM);
  const [accountHistory, setAccountHistory] = useState<SavedLoginAccount[]>(() =>
    mode === "login" ? loginHistory(role) : [],
  );
  const [historyAnchor, setHistoryAnchor] = useState<"identifier" | "name" | null>(null);
  const [error, setError] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const submitted = useRef(false);
  const [candidates, setCandidates] = useState<AccountCandidate[]>([]);
  const [showRecovery, setShowRecovery] = useState(false);
  const [loginModalOpen, setLoginModalOpen] = useState(false);

  const openLoginModal = () => {
    setError("");
    setLoginModalOpen(true);
  };

  const fieldPrefix = mode === "login" ? "account-login" : "student-register";
  const minimumPasswordLength = mode === "login" ? 3 : 8;
  const credentialsAreValid = form.name.trim().length > 0
    && form.identifier.trim().length > 0
    && form.password.length >= minimumPasswordLength;
  const formIsValid = credentialsAreValid
    && (mode === "login" || form.password === form.confirm);

  const submit = async (choice?: AuthRole) => {
    if (submitted.current || (candidates.length > 0 && !choice)) return;
    setError("");
    if (!credentialsAreValid) {
      setError(
        `请填写姓名、${mode === "login" ? "账号" : "学号"}和至少 ${minimumPasswordLength} 位密码`,
      );
      return;
    }
    if (mode === "register" && form.password !== form.confirm) {
      setError("两次输入的密码不一致");
      return;
    }
    submitted.current = true;
    setSubmitting(true);
    setHistoryAnchor(null);
    try {
      const credentials = {
        identifier: form.identifier.trim(),
        name: form.name.trim(),
        password: form.password,
      };
      if (mode === "register") {
        onAuthenticated("student", await authApi.registerStudent(credentials));
        return;
      }
      const identity = await authApi.login(credentials, choice);
      rememberLoginAccount(window.localStorage, identity.accountType, {
        identifier: credentials.identifier,
        name: credentials.name,
      });
      onAuthenticated(identity.accountType, identity);
    } catch (reason) {
      setCandidates(reason instanceof AuthApiError && reason.code === "ACCOUNT_SELECTION_REQUIRED" ? reason.candidates : []);
      setError(reason instanceof Error ? reason.message : "认证失败");
    } finally {
      submitted.current = false;
      setSubmitting(false);
    }
  };

  const updateField = (key: keyof AuthForm, value: string) => {
    setForm(current => ({ ...current, [key]: value }));
    setCandidates([]);
    setError("");
  };

  const selectRememberedAccount = (account: SavedLoginAccount) => {
    setForm((current) => ({
      ...current,
      identifier: account.identifier,
      name: account.name,
      password: "",
    }));
    setCandidates([]);
    setError("");
    setHistoryAnchor(null);
  };

  const forgetAccount = (account: SavedLoginAccount) => {
    forgetRememberedAccount(window.localStorage, account.accountType, account.identifier);
    const nextHistory = loginHistory(role);
    setAccountHistory(nextHistory);
    if (nextHistory.length === 0) setHistoryAnchor(null);
  };

  const accountPicker = accountHistory.length > 0 ? (
    <AccountHistoryPicker
      accounts={accountHistory}
      onForget={forgetAccount}
      onSelect={selectRememberedAccount}
    />
  ) : null;

  const authCard = (
        <div className="role-auth-card">
          <form
            className={`role-auth-form ${mode === "login" ? "!border-0 !bg-transparent !p-0 !shadow-none" : ""}`}
            autoComplete={mode === "login" ? "off" : "on"}
            id={`${fieldPrefix}-auth-form`}
            name={`${fieldPrefix}-auth-form`}
            onSubmit={event => { event.preventDefault(); void submit(); }}
          >
            {mode !== "login" ? (
            <header className="role-auth-form-header">
              <h2>{role === "teacher" ? "发布者" : "用户"}{mode === "register" ? "注册" : "登录"}</h2>
            </header>
            ) : null}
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
                  disabled={submitting}
                  id={`${fieldPrefix}-name`}
                  maxLength={64}
                  name="account-name"
                  onFocus={() => setHistoryAnchor("name")}
                  required
                  value={form.name}
                  onChange={(event) => updateField("name", event.target.value)}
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
                <span>{mode === "login" ? "账号" : "学号"}</span>
                <input
                  autoCapitalize="none"
                  autoComplete="off"
                  disabled={submitting}
                  id={`${fieldPrefix}-username`}
                  maxLength={32}
                  name="account-identifier"
                  onFocus={() => setHistoryAnchor("identifier")}
                  placeholder={mode === "login" ? "学号或工号" : undefined}
                  required
                  spellCheck={false}
                  value={form.identifier}
                  onChange={(event) => updateField("identifier", event.target.value)}
                />
              </label>
              {historyAnchor === "identifier" ? accountPicker : null}
            </div>
            <label htmlFor={`${fieldPrefix}-password`}>
              <span>密码</span>
              <input
                autoComplete={mode === "register" ? "new-password" : "off"}
                disabled={submitting}
                id={`${fieldPrefix}-password`}
                maxLength={128}
                name={mode === "register" ? "new-password" : "account-secret"}
                required
                type="password"
                value={form.password}
                onChange={(event) => updateField("password", event.target.value)}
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
                  disabled={submitting}
                  onChange={(event) => updateField("confirm", event.target.value)}
                />
              </label>
            ) : null}
            {notice ? <p className="role-auth-notice">{notice}</p> : null}
            <p className="role-auth-error" role="alert">{error}</p>
            {candidates.length ? (
              <div className="role-auth-links" role="group" aria-label="选择已验证的账号">
                {candidates.map(candidate => (
                  <button disabled={submitting} key={candidate.choice} onClick={() => void submit(candidate.choice)} type="button">
                    {candidate.displayName} · {candidate.systemRole === "system_admin" ? "系统管理员" : candidate.choice === "teacher" ? "工号账号" : "学号账号"}
                  </button>
                ))}
              </div>
            ) : <button
              className="primary-action role-auth-submit"
              disabled={!formIsValid || submitting}
              type="submit"
            >
              {submitting ? "处理中" : mode === "register" ? "注册并进入" : "登录"}
            </button>}
            <div className="role-auth-links">
              <button disabled={submitting} type="button" onClick={() => onNavigate(mode === "login" ? "register" : "login", "student")}>
                {mode === "login" ? "注册用户账户" : "已有账户，返回登录"}
              </button>
              {mode === "login" ? (
                <button aria-expanded={showRecovery} disabled={submitting} type="button" onClick={() => setShowRecovery(open => !open)}>忘记密码</button>
              ) : null}
            </div>
            {showRecovery && <div className="role-auth-links" role="group" aria-label="选择要找回的账号">
              <button disabled={submitting} onClick={() => onNavigate("forgot", "student")} type="button">找回学号账号</button>
              <button disabled={submitting} onClick={() => onNavigate("forgot", "teacher")} type="button">找回工号账号</button>
            </div>}
          </form>
        </div>
  );

  return (
    <main className={`role-auth-page is-immersive is-intro-${intro.phase} ${mode === "register" || loginModalOpen ? "has-auth-form" : "has-auth-chooser"}`}>
      <section className="role-auth-brand brand-graph-surface">
        <BrandGraph
          centerXRef={intro.centerXRef}
          className="role-auth-brand-graph"
          onReady={intro.start}
        />
      </section>
      {/* 字标在球体落定时展开，打开登录卡片后淡出 */}
      {mode === "login" ? (
        <div className="login-intro-wordmark" aria-hidden="true">
          {"MOYIN".split("").map((letter, index) => (
            <span
              key={`${letter}-${index}`}
              className="login-intro-letter"
              data-letter={letter}
              style={{ ["--start" as string]: `${2 - index}em` }}
            >
              {letter}
            </span>
          ))}
        </div>
      ) : null}
      <section className="role-auth-main" inert={intro.phase === "burst"}>
        {mode === "login" ? (
          <div className="role-auth-chooser">
            <div className="auth-role-switch">
              <button
                className="auth-role-login"
                onClick={openLoginModal}
                type="button"
              >
                登录
                <span aria-hidden="true">→</span>
              </button>
            </div>
          </div>
        ) : null}
        {mode !== "login" ? authCard : null}
      </section>
      {mode === "login" ? (
        <Modal.Backdrop
          className="bg-black/70 backdrop-blur-sm"
          isOpen={loginModalOpen}
          onOpenChange={(isOpen) => {
            if (submitting) return;
            setLoginModalOpen(isOpen);
            if (!isOpen) {
              updateField("password", "");
              setShowRecovery(false);
            }
          }}
          variant="blur"
        >
          <Modal.Container placement="center" scroll="inside" size="md">
            <Modal.Dialog className="auth-modal-dialog relative w-full gap-0 rounded-3xl border border-border/70 bg-surface text-foreground shadow-2xl ring-1 ring-black/10">
              <Modal.CloseTrigger className="auth-modal-close dialog-close-button z-10">
                <DialogCloseIcon />
              </Modal.CloseTrigger>
              <Modal.Header className="auth-modal-header relative gap-4 pr-12 text-left">
                <div aria-hidden="true" className="auth-modal-header-glow pointer-events-none absolute inset-0" />
                <div aria-hidden="true" className="auth-modal-brandmark">
                  <img src="/moyin-logo-mark.png" alt="" />
                </div>
                <div className="auth-modal-heading">
                  <span className="auth-modal-wordmark">MOYIN</span>
                  <Modal.Heading>账号登录</Modal.Heading>
                </div>
              </Modal.Header>
              <Modal.Body className="auth-modal-body text-foreground">
                {authCard}
              </Modal.Body>
            </Modal.Dialog>
          </Modal.Container>
        </Modal.Backdrop>
      ) : null}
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
