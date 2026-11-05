import { useEffect, useRef, useState } from "react";
import { psychologyApi, statusLabel, type Catalog, type Result, type Session, type SupportRequest } from "./api";
import "./psychology.css";

const base = "/student/psychology";
const errorText = (error: unknown) => error instanceof Error ? error.message : "操作未完成";

export function StudentSupportPage({ onBack }: { onBack: () => void }) {
  const [catalog, setCatalog] = useState<Catalog | null>(null);
  const [results, setResults] = useState<Result[]>([]);
  const [requests, setRequests] = useState<SupportRequest[]>([]);
  const [session, setSession] = useState<Session | null>(null);
  const [answers, setAnswers] = useState<Record<string, number>>({});
  const [age, setAge] = useState("");
  const [scaleConsent, setScaleConsent] = useState(false);
  const [supportConsent, setSupportConsent] = useState(false);
  const [reason, setReason] = useState("");
  const [sharedResultId, setSharedResultId] = useState("");
  const [shareConsent, setShareConsent] = useState(false);
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const requestId = useRef(crypto.randomUUID());
  const submitId = useRef(crypto.randomUUID());

  const reload = async (signal?: AbortSignal) => {
    const [nextCatalog, nextResults, nextRequests] = await Promise.all([
      psychologyApi<Catalog>(`${base}/catalog`, "GET", undefined, signal),
      psychologyApi<{ items: Result[] }>(`${base}/results`, "GET", undefined, signal),
      psychologyApi<{ items: SupportRequest[] }>(`${base}/requests`, "GET", undefined, signal),
    ]);
    setCatalog(nextCatalog); setResults(nextResults.items); setRequests(nextRequests.items);
  };
  useEffect(() => {
    const controller = new AbortController();
    void reload(controller.signal).catch(error => { if (!controller.signal.aborted) setNotice(errorText(error)); });
    return () => controller.abort();
  }, []);
  const perform = async (action: () => Promise<void>) => {
    if (busy) return;
    setBusy(true); setNotice("");
    try { await action(); } catch (error) { setNotice(errorText(error)); } finally { setBusy(false); }
  };

  return <main className="psychology-page">
    <header><button type="button" onClick={onBack}>返回我的主页</button><h1>心理支持</h1></header>
    <p>你可以自愿了解自己的近期感受，或向学校指定的支持人员提出请求。自评结果不构成诊断。</p>
    <p className="psychology-callout">此处不提供实时救援。如有立即危险，请联系所在地急救服务或身边可信任的人。</p>
    {notice ? <p role="alert" className="role-auth-error">{notice}</p> : null}
    {!catalog ? <button disabled={busy} onClick={() => void perform(() => reload())}>重新加载</button> : <>
      <section><h2>资料与隐私</h2><p>{catalog.consent.text}</p><p>资料保留期限：{catalog.consent.retentionDays} 天。你可以删除自评结果或撤回请求。</p>
        {catalog.contacts.map((contact, index) => <p key={index}>
          {contact.title} {contact.url && /^https:\/\//i.test(contact.url) ? <a href={contact.url} target="_blank" rel="noreferrer">访问支持渠道</a> : null}
          {contact.phone ? <span> {contact.phone}</span> : null}
        </p>)}
      </section>
      <section><h2>近期感受自评</h2>
        {!session ? <>
          <label>年龄<input inputMode="numeric" type="number" min="18" max="120" value={age} onChange={event => setAge(event.target.value)} /></label>
          <label className="psychology-check"><input type="checkbox" checked={scaleConsent} onChange={event => setScaleConsent(event.target.checked)} />我已阅读以上说明，同意进行并保存本次自评</label>
          {catalog.scales.map(scale => <article key={scale.id}><h3>{scale.title}</h3>
            {scale.sourceUrl && /^https:\/\//i.test(scale.sourceUrl) ? <a href={scale.sourceUrl} target="_blank" rel="noreferrer">资料来源</a> : null}
            {!scale.available ? <p>{scale.unavailableReason || "尚未开放"}</p> : null}
            <button disabled={busy || !scale.available || !scaleConsent || !age} onClick={() => void perform(async () => {
              const next = await psychologyApi<Session>(`${base}/sessions`, "POST", { scaleId: scale.id, version: scale.version, age: Number(age), consentVersion: catalog.consent.version, consent: scaleConsent });
              setSession(next); setAnswers({}); submitId.current = crypto.randomUUID();
            })}>开始自评</button>
          </article>)}
          {catalog.scales.length === 0 ? <p>暂无已审核的自评工具。</p> : null}
        </> : <form onSubmit={event => { event.preventDefault(); void perform(async () => {
          await psychologyApi<Result>(`${base}/sessions/${encodeURIComponent(session.id)}/submit`, "POST", { answers, requestId: submitId.current });
          setSession(null); setAnswers({}); setScaleConsent(false); await reload(); setNotice("本次自评已保存，可在下方查看或删除。");
        }); }}><h3>{session.title}</h3>
          {session.items.map(item => <fieldset key={item.id} disabled={busy}><legend>{item.text}</legend>
            {session.choices.map(choice => <label className="psychology-check" key={choice.value}><input type="radio" required name={item.id} checked={answers[item.id] === choice.value} onChange={() => { setAnswers(previous => ({ ...previous, [item.id]: choice.value })); submitId.current = crypto.randomUUID(); }} />{choice.label}</label>)}
          </fieldset>)}
          <button disabled={busy || session.items.some(item => answers[item.id] === undefined)}>完成并保存</button>
          <button type="button" disabled={busy} onClick={() => { setSession(null); setAnswers({}); }}>取消填写</button>
        </form>}
      </section>
      <section><h2>我的自评结果</h2>{results.length === 0 ? <p>暂无结果。</p> : results.map(result => <article key={result.id}>
        <h3>{result.title}</h3><p>{new Date(result.completedAt).toLocaleString("zh-CN")} · 得分 {result.score}（原始分 {result.rawScore}）</p>
        <p>{result.interpretation}</p><button disabled={busy} onClick={() => void perform(async () => {
          await psychologyApi(`${base}/results/${encodeURIComponent(result.id)}`, "DELETE");
          if (sharedResultId === result.id) { setSharedResultId(""); setShareConsent(false); }
          await reload();
        })}>删除此结果</button>
      </article>)}</section>
      <section><h2>向人工支持人员提出请求</h2>
        <p>提交后，学校指定的支持人员可以阅读你填写的原因。只有你主动选择并同意，才会分享自评结果。</p>
        {!catalog.supportAvailable ? <p>学校支持入口尚未开放，请使用上方已公布的支持渠道。</p> : null}
        <form onSubmit={event => { event.preventDefault(); void perform(async () => {
          await psychologyApi(`${base}/requests`, "POST", { reason, consent: supportConsent, consentVersion: catalog.consent.version, requestId: requestId.current,
            sharedResultId: sharedResultId || undefined, shareResultConsent: !!sharedResultId && shareConsent });
          setReason(""); setSupportConsent(false); setSharedResultId(""); setShareConsent(false); requestId.current = crypto.randomUUID(); await reload(); setNotice("请求已提交，请在下方查看处理状态。");
        }); }}><fieldset disabled={busy || !catalog.supportAvailable}>
          <label>希望获得什么帮助<textarea required maxLength={4000} value={reason} onChange={event => { setReason(event.target.value); requestId.current = crypto.randomUUID(); }} /></label>
          <label>分享自评结果（可选）<select value={sharedResultId} onChange={event => { setSharedResultId(event.target.value); setShareConsent(false); requestId.current = crypto.randomUUID(); }}><option value="">不分享</option>{results.map(result => <option key={result.id} value={result.id}>{result.title} · {new Date(result.completedAt).toLocaleDateString("zh-CN")}</option>)}</select></label>
          {sharedResultId ? <label className="psychology-check"><input type="checkbox" checked={shareConsent} onChange={event => { setShareConsent(event.target.checked); requestId.current = crypto.randomUUID(); }} />我同意将所选结果分享给指定支持人员</label> : null}
          <label className="psychology-check"><input required type="checkbox" checked={supportConsent} onChange={event => setSupportConsent(event.target.checked)} />我已阅读说明，同意保存请求并由指定支持人员查看</label>
          <button disabled={!supportConsent || !reason.trim() || (!!sharedResultId && !shareConsent)}>提交请求</button>
        </fieldset></form>
      </section>
      <section><h2>我的支持请求</h2><button disabled={busy} onClick={() => void perform(() => reload())}>刷新状态</button>
        {requests.length === 0 ? <p>暂无请求。</p> : requests.map(request => <article key={request.id}><p>{new Date(request.createdAt).toLocaleString("zh-CN")} · {statusLabel[request.status] || request.status}</p>
          {request.reason ? <p className="psychology-private-text">{request.reason}</p> : null}
          {!["withdrawn", "expired"].includes(request.status) ? <button disabled={busy} onClick={() => void perform(async () => {
            await psychologyApi(`${base}/requests/${encodeURIComponent(request.id)}`, "DELETE"); await reload();
          })}>撤回请求并清除内容</button> : null}
        </article>)}
      </section>
    </>}
  </main>;
}
