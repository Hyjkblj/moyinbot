import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import Markdown from "react-markdown";
import { randomUuid } from "../../utils/randomUuid";
import { ApiError } from "./api";
import { sendAssistantMessage } from "./assistantApi";
import { assistantHistory, isAssistantActionAllowed, type ActionScope, type AssistantAction, type ChatContext, type ChatTurn } from "./assistantProtocol";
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

function selectedPageText() {
  const target = document.activeElement;
  if (target instanceof HTMLInputElement || target instanceof HTMLTextAreaElement) {
    if (target instanceof HTMLInputElement && !["text", "search"].includes(target.type)) return "";
    return target.value.slice(target.selectionStart ?? 0, target.selectionEnd ?? 0).slice(0, 2_000);
  }
  return window.getSelection()?.toString().slice(0, 2_000) ?? "";
}

export function AssistantChat({ session, audience, active, question, onAction, generalContext }: {
  session: WorkAssistantSession | null;
  audience: "teacher" | "student";
  active: boolean;
  question: AssistantQuestion | null;
  onAction: (action: AssistantAction) => void;
  generalContext?: Extract<ChatContext, { kind: "general" }>;
}) {
  const [message, setMessage] = useState("");
  const [selectedText, setSelectedText] = useState("");
  const [fieldIds, setFieldIds] = useState<string[] | undefined>();
  const [turns, setTurns] = useState<ChatTurn[]>([]);
  const [error, setError] = useState("");
  const [sending, setSending] = useState(false);
  const controller = useRef<AbortController | null>(null);
  const contextKey = useRef<string>();
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const bottomRef = useRef<HTMLDivElement>(null);
  const stop = useCallback(() => { controller.current?.abort(); controller.current = null; setSending(false); }, []);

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

  const clear = () => { stop(); setTurns([]); setError(""); setMessage(""); setSelectedText(""); setFieldIds(undefined); contextKey.current = undefined; };
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (controller.current || !message.trim()) return;
    const outgoing = message.trim();
    const abort = new AbortController();
    controller.current = abort;
    setSending(true); setError("");
    const timeout = window.setTimeout(() => abort.abort("timeout"), 40_000);
    try {
      const requestId = randomUuid();
      const reply = await sendAssistantMessage({
        audience, requestId, context: session ? requestContext(session, fieldIds) : generalContext ?? { kind: "general" }, contextKey: contextKey.current,
        message: outgoing, selectedText, history: assistantHistory(turns),
      }, abort.signal);
      if (abort.signal.aborted || controller.current !== abort) return;
      if (reply.requestId !== requestId || !reply.contextKey || !Array.isArray(reply.facts)
        || !Array.isArray(reply.actions) || !Array.isArray(reply.citations)) throw new Error("助手返回格式无效，请重试。");
      contextKey.current = reply.contextKey;
      setTurns((current) => [...current.slice(-11), { message: outgoing, reply }]);
      setMessage(""); setSelectedText(""); setFieldIds(undefined);
    } catch (reason) {
      if (controller.current !== abort) return;
      if (abort.signal.aborted) {
        if (abort.signal.reason === "timeout") setError("回答超时，问题已保留，请稍后重试。");
        return;
      }
      if (reason instanceof ApiError && [401, 403, 404, 409].includes(reason.status)) {
        setTurns([]); contextKey.current = undefined;
        setError(reason.status === 401 ? "登录已失效，请重新登录后再试。"
          : reason.status === 409 ? "当前内容或依据已变化，旧对话已清除，请重新提问。"
            : session ? "当前任务已无法访问，请返回流程核对权限。" : "当前账号暂不能使用工作助手，请核对登录身份。");
      } else setError(reason instanceof Error ? reason.message : "回答失败，问题已保留，请重试。");
    } finally {
      window.clearTimeout(timeout);
      if (controller.current === abort) { controller.current = null; setSending(false); }
    }
  };

  const scope = actionScope(session);
  return <section className="assistant-chat" aria-label={session ? "当前任务 Chat" : "通用 Chat"}>
    <div className="assistant-chat-context">
      <div><strong>{session?.flowName ?? "通用对话"}</strong>{session && <small>{session.kind === "student_node" ? session.nodeTitle
        : session.kind === "teacher_export" ? "当前导出任务" : session.scope === "saved_draft" ? "已保存草稿" : "已发布版本"}</small>}</div>
      <button type="button" onClick={clear} disabled={!turns.length && !sending && !selectedText && !message}>{audience === "teacher" && <AssistantIcon name="clear" size={14} />}清空对话</button>
    </div>
    {audience === "teacher" ? <details className="assistant-model-info"><summary>对话与隐私</summary><p>问题{session ? "及必要任务内容" : "及必要流程摘要"}将发送至 DeepSeek。流程状态以系统查询为准。</p></details>
      : <p className="assistant-chat-disclosure">{session ? "问题及必要任务内容将发送至 DeepSeek。" : "一般对话由 DeepSeek 回答，流程状态以系统查询为准。"}</p>}
    <div className="assistant-chat-transcript" role="log" aria-label="助手对话" aria-relevant="additions">
      {!turns.length && (audience === "teacher" ? <div className="assistant-chat-welcome">
        <span className="assistant-empty-mark"><AssistantIcon name="assistant" size={30} /></span>
        <h3>今天需要处理什么？</h3>
        <div className="assistant-question-shortcuts">{(session ? ["当前任务进展如何？", "请解释当前任务的主要要求。"] : ["哪些流程已全部完成？", "查看我的流程进度"]).map((prompt) => <button type="button" key={prompt} disabled={sending} onClick={() => { setMessage(prompt); setFieldIds(undefined); setError(""); inputRef.current?.focus(); }}><AssistantIcon name="chat" size={15} /><span>{prompt}</span></button>)}</div>
      </div> : <p className="assistant-muted">{!session ? "有什么可以帮你？" : session.kind === "student_node" ? "可询问填写要求、历史参考的依据或退回意见。" : "可询问已保存配置、进度口径或导出状态。"}</p>)}
      {turns.map((turn) => <article className="assistant-chat-turn" key={turn.reply.requestId}>
        <div className="assistant-chat-question"><small>你</small><p>{turn.message}</p></div>
        <div className="assistant-chat-answer"><small>工作助手 · {new Date(turn.reply.asOf).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" })}</small>
          {turn.reply.degraded && <p className="assistant-chat-fallback">{session ? "本次使用业务事实说明，模型解释暂不可用。" : "模型回答暂不可用，请稍后重试。"}</p>}
          <Markdown allowedElements={allowedMarkdown} unwrapDisallowed skipHtml>{turn.reply.answer}</Markdown>
          {turn.reply.facts.length > 0 && <FactRows facts={turn.reply.facts.slice(0, 4)} />}
          {turn.reply.facts.length > 4 && <details className="assistant-chat-citations"><summary>其余 {turn.reply.facts.length - 4} 项业务事实</summary><FactRows facts={turn.reply.facts.slice(4)} /></details>}
          {turn.reply.citations.length > 0 && <details className="assistant-chat-citations"><summary>查看本次依据</summary>{turn.reply.citations.map((citation) => <section key={citation.id}><strong>{citation.label}</strong><p>{citation.excerpt}</p></section>)}</details>}
          <div className="assistant-reference-actions">{turn.reply.actions.filter((action) => isAssistantActionAllowed(action, scope)).map((action) => <button key={action.id} type="button" onClick={() => onAction(action)}>{action.label}</button>)}</div>
        </div>
      </article>)}
      <div ref={bottomRef} />
    </div>
    <form className="assistant-chat-compose" onSubmit={(event) => void submit(event)}>
      {selectedText && <label className="assistant-selected-text">本次附带的文字（可修改）<textarea value={selectedText} onChange={(event) => setSelectedText(event.target.value)} maxLength={2_000} rows={3} /><button type="button" onClick={() => setSelectedText("")}>移除附带文字</button></label>}
      <label className={`assistant-chat-input-label${audience === "teacher" ? " assistant-sr-only" : ""}`} htmlFor="assistant-chat-message">{session ? "询问当前任务" : "发送消息"}</label>
      <textarea id="assistant-chat-message" ref={inputRef} value={message} onChange={(event) => setMessage(event.target.value)} maxLength={2_000} rows={3} placeholder={audience === "teacher" ? "输入问题…" : session ? "例如：这个参考值是如何得出的？" : "输入你的问题…"} disabled={sending} />
      <div className="assistant-chat-compose-actions">
        <button type="button" disabled={sending} onMouseDown={(event) => event.preventDefault()} onClick={() => {
          const text = selectedPageText();
          if (text) { setSelectedText(text); setError(""); }
          else setError("请先选中需要询问的文字，再点击此处。不会自动发送整份表单。");
        }}>{audience === "teacher" && <AssistantIcon name="attach" size={15} />}{audience === "teacher" ? "附带文字" : "附带选中文字"}</button>
        {sending ? <button type="button" onClick={stop}>停止</button> : <button type="submit" disabled={!message.trim()}>{audience === "teacher" && <AssistantIcon name="send" size={15} />}发送</button>}
      </div>
      {sending && <p role="status" className="assistant-muted">正在生成回答…</p>}
      {error && <p role="alert" className="assistant-request-error">{error}</p>}
    </form>
  </section>;
}
