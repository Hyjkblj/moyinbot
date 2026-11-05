import { useEffect, useState } from "react";
import { psychologyApi, statusLabel, type SupportRequest } from "./api";
import "./psychology.css";

export function PsychologySupportPage({ onBack }: { onBack: () => void }) {
  const [items, setItems] = useState<SupportRequest[]>([]);
  const [notes, setNotes] = useState<Record<string, string>>({});
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [offset, setOffset] = useState(0);
  const [total, setTotal] = useState(0);
  const load = async (pageOffset = 0, signal?: AbortSignal) => {
    const response = await psychologyApi<{ items: SupportRequest[]; total: number }>(`/psychology-support/requests?limit=100&offset=${pageOffset}`, "GET", undefined, signal);
    setItems(response.items); setNotes({}); setOffset(pageOffset); setTotal(response.total);
  };
  useEffect(() => {
    const controller = new AbortController();
    void load(0, controller.signal).catch(error => { if (!controller.signal.aborted) setNotice(error instanceof Error ? error.message : "加载失败"); });
    return () => controller.abort();
  }, []);
  const act = async (action: () => Promise<void>) => {
    if (busy) return;
    setBusy(true); setNotice("");
    try { await action(); } catch (error) { setNotice(error instanceof Error ? error.message : "操作失败"); } finally { setBusy(false); }
  };
  return <main className="psychology-page"><header><button onClick={onBack}>返回主页</button><h1>人工心理支持队列</h1></header>
    <p>仅学校指定的支持人员可访问。处理状态记录用于接洽，不代表专业诊断或已完成医疗转介。</p>
    {notice ? <p role="alert" className="role-auth-error">{notice}</p> : null}
    <button disabled={busy} onClick={() => void act(() => load(offset))}>刷新队列</button>
    <p>共 {total} 条请求</p>
    <button disabled={busy || offset === 0} onClick={() => void act(() => load(Math.max(0, offset - 100)))}>上一页</button>
    <button disabled={busy || offset + 100 >= total} onClick={() => void act(() => load(offset + 100))}>下一页</button>
    {items.map(item => <section key={item.id}><h2>{item.studentName} {item.studentNo}</h2>
      <p>{new Date(item.createdAt).toLocaleString("zh-CN")} · {statusLabel[item.status] || item.status}</p>
      {item.reason ? <p className="psychology-private-text">{item.reason}</p> : null}
      {item.sharedResult ? <article><h3>学生主动分享的结果：{item.sharedResult.title}</h3><p>得分：{item.sharedResult.score}</p><p>{item.sharedResult.interpretation}</p></article> : null}
      {item.staffNote ? <p className="psychology-private-text">处理备注：{item.staffNote}</p> : null}
      {["pending", "accepted", "contacted"].includes(item.status) ? <>
        <label>本次处理备注<textarea maxLength={4000} value={notes[item.id] || ""} onChange={event => setNotes(previous => ({ ...previous, [item.id]: event.target.value }))} /></label>
        {(item.status === "pending" ? ["accepted"] : item.status === "accepted" ? ["contacted", "closed"] : ["closed"]).map(status => <button key={status} disabled={busy} onClick={() => void act(async () => {
          await psychologyApi(`/psychology-support/requests/${encodeURIComponent(item.id)}`, "PUT", { status, note: notes[item.id] || "", expectedVersion: item.version }); await load(offset);
        })}>{statusLabel[status]}</button>)}
      </> : null}
    </section>)}
    {items.length === 0 && !notice ? <p>暂无支持请求。</p> : null}
  </main>;
}
