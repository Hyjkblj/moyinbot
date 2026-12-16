import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import Markdown from "react-markdown";
import { randomUuid } from "../../utils/randomUuid";
import { ApiError } from "./api";
import { controlStuBuddyConversation, getStuBuddyConversation, sendAssistantMessage } from "./assistantApi";
import { assistantHistory, isAssistantActionAllowed, type ActionScope, type AssistantAction, type ChatContext, type ChatTurn, type StuBuddyConversation } from "./assistantProtocol";
import type { AssistantQuestion, WorkAssistantSession } from "./WorkAssistantContext";
import { AssistantIcon } from "./AssistantIcon";

const allowedMarkdown = ["p", "strong", "em", "ul", "ol", "li", "code", "pre", "blockquote", "br", "h3", "h4", "hr"];

function FactRows({ facts }: { facts: AssistantReplyFacts }) {
  return <dl className="assistant-chat-facts">{facts.map((fact) => <div key={fact.id}><dt>{fact.label}</dt><dd>{fact.value ?? "暂无可靠依据"}{fact.value !== null && fact.unit && !String(fact.value).endsWith(fact.unit) ? ` ${fact.unit}` : ""}</dd></div>)}</dl>;
}
type AssistantReplyFacts = ChatTurn["reply"]["facts"];

function requestContext(session: WorkAssistantSession | null, fieldIds?: string[]): ChatContext {
  if (!session) return { kind: "general" };
  if (session.kind === "student_node") return {
    kind: session.kind, nodeInstanceId: session.nodeInstanceId,
    fieldIds: (fieldIds ?? (session.emptyFieldIds.length ? session.emptyFieldIds : session.textFieldIds)).slice(0, 20),
  };
  if (session.kind === "teacher_export") return { kind: session.kind, jobId: session.jobId };
  return { kind: session.kind, flowId: session.flowId, scope: session.scope, versionId: session.versionId, nodeKey: session.nodeKey };
}

function actionScope(session: WorkAssistantSession | null): ActionScope {
  if (!session) return { kind: "general" };
  if (session.kind === "student_node") return { kind: session.kind, nodeInstanceId: session.nodeInstanceId, fieldIds: session.textFieldIds };
  if (session.kind === "teacher_flow") return { kind: session.kind, flowId: session.flowId, versionId: session.versionId, reviewNodeKeys: session.reviewNodeKeys };
  return { kind: session.kind };
}

export function AssistantChat({ session, audience, active, question, onAction, generalContext, taskVersion, businessRevision }: {
  session: WorkAssistantSession | null;
  audience: "teacher" | "student";
  active: boolean;
  question: AssistantQuestion | null;
  onAction: (action: AssistantAction) => void;
  generalContext?: Extract<ChatContext, { kind: "general" }>;
  taskVersion: string;
  businessRevision: number;
}) {
  const [message, setMessage] = useState("");
  const [fieldIds, setFieldIds] = useState<string[] | undefined>();
  const [turns, setTurns] = useState<ChatTurn[]>([]);
  const [stuBuddy, setStuBuddy] = useState<StuBuddyConversation | null>(null);
  const [error, setError] = useState("");
  const [sending, setSending] = useState(false);
  const [controlling, setControlling] = useState(false);
  const [loading, setLoading] = useState(false);
  const [reload, setReload] = useState(0);
  const controller = useRef<AbortController | null>(null);
  const control = useRef<AbortController | null>(null);
  const retry = useRef<{ fingerprint: string; requestId: string } | undefined>(undefined);
  const contextKey = useRef<string | undefined>(undefined);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const bottomRef = useRef<HTMLDivElement>(null);
  const stop = useCallback(() => { controller.current?.abort(); controller.current = null; setSending(false); }, []);
  const isStuBuddy = audience === "student";

  useEffect(() => {
    if (!isStuBuddy || !active) return;
    const abort = new AbortController();
    setLoading(true);
    void getStuBuddyConversation(abort.signal).then((conversation) => {
      if (abort.signal.aborted || control.current) return;
      setStuBuddy(conversation);
      setTurns(conversation.turns);
    }).catch((reason) => {
      if (abort.signal.aborted || control.current) return;
      setStuBuddy(null);
      setTurns([]);
      setError(reason instanceof Error ? reason.message : "StuBuddy 对话读取失败");
    }).finally(() => {
      if (!abort.signal.aborted) setLoading(false);
    });
    return () => abort.abort();
  }, [active, isStuBuddy, reload, taskVersion, businessRevision, session?.kind, generalContext?.currentInstanceId]);

  useEffect(() => {
    if (isStuBuddy) stop();
  }, [isStuBuddy, taskVersion, businessRevision, session?.kind, generalContext?.currentInstanceId, stop]);

  useEffect(() => () => control.current?.abort(), []);

  useEffect(() => {
    if (!active) stop();
    return () => { controller.current?.abort(); };
  }, [active, stop]);
  useEffect(() => {
    if (!question) return;
    setMessage(question.message);
    setFieldIds(question.fieldIds);
    setError("");
    inputRef.current?.focus();
  }, [question]);
  useEffect(() => { if (active) bottomRef.current?.scrollIntoView({ block: "nearest" }); }, [active, turns.length]);

  const applyConversationControl = async (
    action: "new" | "clear" | "capture" | "continuation",
    captureEnabled?: boolean,
    continuationEnabled?: boolean,
  ) => {
    if (!stuBuddy || loading || controller.current || control.current) return;
    const abort = new AbortController();
    control.current = abort;
    setControlling(true);
    setError("");
    try {
      const next = await controlStuBuddyConversation({
        conversationId: stuBuddy.conversationId, revision: stuBuddy.revision, action,
        captureEnabled, continuationEnabled,
      }, abort.signal);
      if (abort.signal.aborted) return;
      setStuBuddy(next);
      setTurns(next.turns);
      retry.current = undefined;
      if (action === "new" || action === "clear") { setMessage(""); setFieldIds(undefined); }
    } catch (reason) {
      if (abort.signal.aborted) return;
      setError(reason instanceof Error ? reason.message : "StuBuddy 操作失败");
      setReload((value) => value + 1);
    } finally {
      if (!abort.signal.aborted) { control.current = null; setControlling(false); }
    }
  };
  const clear = () => {
    if (isStuBuddy) { void applyConversationControl("clear"); return; }
    stop(); setTurns([]); setError(""); setMessage(""); setFieldIds(undefined); contextKey.current = undefined;
  };
  const submit = async (event?: FormEvent, quickMessage?: string) => {
    event?.preventDefault();
    const outgoing = (quickMessage ?? message).trim();
    if (controller.current || control.current || !outgoing || (isStuBuddy && (!stuBuddy || loading))) return;
    const context = session ? requestContext(session, quickMessage === undefined ? fieldIds : undefined) : generalContext ?? { kind: "general" as const };
    if (quickMessage !== undefined) { setMessage(outgoing); setFieldIds(undefined); }
    const abort = new AbortController();
    controller.current = abort;
    setSending(true); setError("");
    const timeout = window.setTimeout(() => abort.abort("timeout"), 40_000);
    try {
      const fingerprint = JSON.stringify([stuBuddy?.conversationId, outgoing, context]);
      const requestId = isStuBuddy && retry.current?.fingerprint === fingerprint ? retry.current.requestId : randomUuid();
      if (isStuBuddy) retry.current = { fingerprint, requestId };
      const reply = await sendAssistantMessage({
        audience, requestId, context, contextKey: isStuBuddy ? undefined : contextKey.current,
        message: outgoing, history: isStuBuddy ? [] : assistantHistory(turns),
        ...(stuBuddy ? { conversationId: stuBuddy.conversationId, conversationRevision: stuBuddy.revision } : {}),
      }, abort.signal);
      if (abort.signal.aborted || controller.current !== abort) return;
      if (reply.requestId !== requestId || !reply.contextKey || !Array.isArray(reply.facts)
        || !Array.isArray(reply.actions) || !Array.isArray(reply.citations)
        || (stuBuddy && (reply.conversationId !== stuBuddy.conversationId || !reply.conversationRevision))) {
        throw new Error("助手返回格式无效，请重试。");
      }
      contextKey.current = reply.contextKey;
      setTurns((current) => [...current.filter((turn) => turn.reply.requestId !== requestId).slice(isStuBuddy ? -23 : -11), { message: outgoing, reply }]);
      const revision = reply.conversationRevision;
      if (stuBuddy && revision) {
        setStuBuddy({ ...stuBuddy, revision, sourceCapacityReached: reply.sourceCapacityReached ?? stuBuddy.sourceCapacityReached });
      }
      retry.current = undefined;
      setMessage(""); setFieldIds(undefined);
    } catch (reason) {
      if (controller.current !== abort) return;
      if (abort.signal.aborted) {
        if (abort.signal.reason === "timeout") {
          setError("回答超时，问题已保留，请稍后重试。");
          if (isStuBuddy) setReload((value) => value + 1);
        }
        return;
      }
      if (reason instanceof ApiError && [401, 403, 404, 409].includes(reason.status)) {
        if (isStuBuddy) {
          setReload((value) => value + 1);
        } else { setTurns([]); contextKey.current = undefined; }
        setError(reason.status === 401 ? "登录已失效，请重新登录后再试。"
          : reason.status === 409 ? (isStuBuddy ? "对话或任务状态已变化，请稍后重试。" : "当前内容或依据已变化，旧对话已清除，请重新提问。")
            : session ? "当前任务已无法访问，请返回流程核对权限。" : "当前账号暂不能使用工作助手，请核对登录身份。");
      } else setError(reason instanceof Error ? reason.message : "回答失败，问题已保留，请重试。");
    } finally {
      window.clearTimeout(timeout);
      if (controller.current === abort) { controller.current = null; setSending(false); }
    }
  };

  const scope = actionScope(session);
  const busy = sending || controlling || loading;
  const studentUnavailable = isStuBuddy && (busy || !stuBuddy);
  const prompts = audience === "student"
    ? session ? ["这个任务需要我完成什么？", "这个任务下一步怎么做？"] : ["我还有哪些流程没有完成？", "查看我的流程进度"]
    : session ? ["当前任务进展如何？", "请解释当前任务的主要要求。"] : ["哪些流程已全部完成？", "查看我的流程进度"];
  return <section className={`assistant-chat${isStuBuddy ? " is-stubuddy" : ""}`} aria-label={isStuBuddy ? "StuBuddy 学伴" : session ? "当前任务 Chat" : "通用 Chat"}>
    <div className="assistant-chat-context">
      <div><strong>{isStuBuddy ? "StuBuddy" : session?.flowName ?? "通用对话"}</strong>{session && <small>{session.kind === "student_node" ? session.nodeTitle
        : session.kind === "teacher_export" ? "当前导出任务" : session.scope === "saved_draft" ? "已保存草稿" : "已发布版本"}</small>}</div>
      <div className="assistant-chat-context-actions">
        {isStuBuddy && <button type="button" onClick={() => void applyConversationControl("new")} disabled={studentUnavailable}>新对话</button>}
        <button type="button" onClick={clear} disabled={isStuBuddy ? studentUnavailable : !turns.length && !sending && !message}><AssistantIcon name="clear" size={14} />清空对话</button>
      </div>
    </div>
    <div className="assistant-chat-transcript" role="log" aria-label="助手对话" aria-relevant="additions">
      {!turns.length && !loading && <div className="assistant-chat-welcome">
        <span className="assistant-empty-mark"><AssistantIcon name="assistant" size={30} /></span>
        <h3>{audience === "student" ? "今天有什么需要帮忙？" : "今天需要处理什么？"}</h3>
        <div className="assistant-question-shortcuts">{prompts.map((prompt) => <button type="button" key={prompt} disabled={sending || studentUnavailable} onClick={() => {
          if (isStuBuddy && !session) { void submit(undefined, prompt); return; }
          setMessage(prompt); setFieldIds(undefined); setError(""); inputRef.current?.focus();
        }}><AssistantIcon name="chat" size={15} /><span>{prompt}</span></button>)}</div>
      </div>}
      {!loading && turns.map((turn) => <article className="assistant-chat-turn" key={turn.reply.requestId}>
        <div className="assistant-chat-question"><small>你</small><p>{turn.message}</p></div>
        <div className="assistant-chat-answer"><small>{isStuBuddy ? "StuBuddy" : "工作助手"} · {new Date(turn.reply.asOf).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" })}</small>
          {turn.reply.degraded && <p className="assistant-chat-fallback">{session ? "本次使用业务事实说明，模型解释暂不可用。" : "模型回答暂不可用，请稍后重试。"}</p>}
          <Markdown allowedElements={allowedMarkdown} unwrapDisallowed skipHtml>{turn.reply.answer}</Markdown>
          {turn.reply.facts.length > 0 && <FactRows facts={turn.reply.facts.slice(0, 4)} />}
          {turn.reply.facts.length > 4 && <details className="assistant-chat-citations"><summary>其余 {turn.reply.facts.length - 4} 项业务事实</summary><FactRows facts={turn.reply.facts.slice(4)} /></details>}
          {audience !== "student" && turn.reply.citations.length > 0 && <details className="assistant-chat-citations"><summary>查看本次依据</summary>{turn.reply.citations.map((citation) => <section key={citation.id}><strong>{citation.label}</strong><p>{citation.excerpt}</p></section>)}</details>}
          <div className="assistant-reference-actions">{turn.reply.actions.filter((action) => isAssistantActionAllowed(action, scope)).map((action) => <button key={action.id} type="button" onClick={() => onAction(action)}>{action.label}</button>)}</div>
        </div>
      </article>)}
      <div ref={bottomRef} />
    </div>
    <form className="assistant-chat-compose" onSubmit={(event) => void submit(event)}>
      <label className="assistant-chat-input-label assistant-sr-only" htmlFor="assistant-chat-message">{session ? "询问当前任务" : "发送消息"}</label>
      <div className="assistant-chat-input-shell">
        <textarea id="assistant-chat-message" ref={inputRef} value={message} onChange={(event) => setMessage(event.target.value)} maxLength={2_000} rows={3} placeholder={isStuBuddy ? "给 StuBuddy 发送消息" : "输入问题…"} disabled={sending || (isStuBuddy && controlling)} />
        <div className="assistant-chat-compose-actions">
          {isStuBuddy && <button
            type="button"
            className="assistant-continuation-toggle"
            aria-pressed={stuBuddy?.continuationEnabled ?? false}
            disabled={studentUnavailable || !stuBuddy?.continuationAllowed}
            title={stuBuddy?.continuationAllowed ? "开启后可在网页与企业微信之间继续对话" : "请先绑定企业微信并开启个人化"}
            onClick={() => void applyConversationControl("continuation", undefined, !stuBuddy?.continuationEnabled)}
          ><AssistantIcon name="devices" size={16} /><span>跨端续聊</span></button>}
          {sending
            ? <button type="button" className={isStuBuddy ? "assistant-composer-send" : undefined} aria-label="停止生成" onClick={stop}>{isStuBuddy ? <AssistantIcon name="stop" size={18} /> : "停止"}</button>
            : <button type="submit" className={isStuBuddy ? "assistant-composer-send" : undefined} aria-label="发送消息" disabled={!message.trim() || studentUnavailable}><AssistantIcon name={isStuBuddy ? "arrow-up" : "send"} size={isStuBuddy ? 21 : 15} />{!isStuBuddy && "发送"}</button>}
        </div>
      </div>
      {sending && <p role="status" className="assistant-muted">正在生成回答…</p>}
      {loading && <p role="status" className="assistant-muted">正在读取对话…</p>}
      {stuBuddy?.sourceCapacityReached && <p role="status" className="assistant-muted">记忆来源已达上限，仍可继续对话。</p>}
      {error && <p role="alert" className="assistant-request-error">{error}</p>}
      {isStuBuddy && !stuBuddy && !loading && error && <button type="button" onClick={() => { setError(""); setReload((value) => value + 1); }}>重试读取</button>}
    </form>
  </section>;
}
