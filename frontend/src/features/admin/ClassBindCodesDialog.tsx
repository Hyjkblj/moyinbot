import { DialogCloseButton } from "../../components/ui/DialogCloseButton";
import { useEffect, useRef, useState } from 'react';
import { buildClassBindCodesCsv } from '../../utils/classBindCodesCsv';
import { randomUuid } from '../../utils/randomUuid';
import './classBindCodes.css';

type PreviewItem = {
  studentNo: string;
  name: string;
  accountId: number | null;
  eligible: boolean;
  reason: string | null;
  existingCodeCount: number;
  bindingCount: number;
};
type ClassPreview = {
  className: string;
  total: number;
  eligibleCount: number;
  skippedCount: number;
  existingCodeCount: number;
  existingBindingCount: number;
  digest: string;
  items: PreviewItem[];
};
type IssuedCode = {
  codeId: string;
  accountId: number;
  studentNo: string;
  name: string;
  code: string;
  command: string;
  expiresAt: null;
};
type ClassIssueResult = {
  requestId: string;
  className: string;
  total: number;
  issuedCount: number;
  skippedCount: number;
  items: IssuedCode[];
  skipped: PreviewItem[];
};

class BindCodeApiError extends Error {
  constructor(public readonly status: number, message: string) {
    super(message);
  }
}

async function post<T>(path: string, body: unknown, signal: AbortSignal): Promise<T> {
  const response = await fetch('/api/bot/bind-codes/' + path, {
    method: 'POST',
    credentials: 'include',
    cache: 'no-store',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
    signal,
  });
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    throw new BindCodeApiError(response.status, typeof data?.detail === 'string' ? data.detail : '操作失败，请重新检查后再试');
  }
  return data as T;
}

function downloadCsv(result: ClassIssueResult) {
  const blob = new Blob([buildClassBindCodesCsv(result.className, result.items)], { type: 'text/csv;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  const classLabel = (result.className || '未分班').replace(/[<>:"/\\|?*\u0000-\u001f]/g, '_');
  anchor.href = url;
  anchor.download = `${classLabel}-Bot绑定码.csv`;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function ClassBindCodesDialog({ className, onClose }: { className: string; onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const currentRequest = useRef<AbortController | null>(null);
  const operation = useRef<'preview' | 'issue' | 'revoke' | null>(null);
  const mounted = useRef(false);
  const [preview, setPreview] = useState<ClassPreview | null>(null);
  const [result, setResult] = useState<ClassIssueResult | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState<'issue' | 'revoke' | null>(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [revoked, setRevoked] = useState(false);
  const [confirmAction, setConfirmAction] = useState<'close' | 'revoke' | null>(null);

  const loadPreview = async () => {
    if (operation.current) return;
    const controller = new AbortController();
    currentRequest.current = controller;
    operation.current = 'preview';
    setLoading(true);
    setError('');
    setPreview(null);
    try {
      const data = await post<ClassPreview>('class-preview', { className }, controller.signal);
      if (!controller.signal.aborted && mounted.current) setPreview(data);
    } catch (reason) {
      if (!controller.signal.aborted && mounted.current) {
        setError(reason instanceof BindCodeApiError ? reason.message : '无法读取班级，请检查网络后重新预览');
      }
    } finally {
      if (currentRequest.current === controller && mounted.current) {
        operation.current = null;
        setLoading(false);
      }
    }
  };

  useEffect(() => {
    mounted.current = true;
    operation.current = null;
    if (!dialog.current?.open) dialog.current?.showModal();
    void loadPreview();
    return () => {
      mounted.current = false;
      currentRequest.current?.abort();
      operation.current = null;
    };
    // This component is keyed by className so a new class starts with fresh state.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [className]);

  useEffect(() => {
    if (!result || revoked) return;
    const warnBeforeLeave = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = '';
    };
    window.addEventListener('beforeunload', warnBeforeLeave);
    return () => window.removeEventListener('beforeunload', warnBeforeLeave);
  }, [result, revoked]);

  const close = () => {
    if (operation.current === 'issue' || operation.current === 'revoke') return;
    if (result && !revoked) {
      setConfirmAction('close');
      return;
    }
    currentRequest.current?.abort();
    onClose();
  };

  const issue = async () => {
    if (!preview || !preview.eligibleCount || operation.current) return;
    let requestId: string;
    try { requestId = randomUuid(); }
    catch (reason) {
      setError(reason instanceof Error ? reason.message : '当前浏览器无法生成安全的请求标识');
      return;
    }
    const controller = new AbortController();
    currentRequest.current = controller;
    operation.current = 'issue';
    setBusy('issue');
    setError('');
    setNotice('');
    try {
      const data = await post<ClassIssueResult>('class-issue', {
        className,
        digest: preview.digest,
        requestId,
      }, controller.signal);
      if (!controller.signal.aborted && mounted.current) {
        setResult(data);
        setPreview(null);
      }
    } catch (reason) {
      if (!controller.signal.aborted && mounted.current) {
        setPreview(null);
        setError(reason instanceof BindCodeApiError
          ? `${reason.message}。请重新预览并确认后生成。`
          : '未收到生成结果，服务器可能已完成发码。原响应无法恢复；请重新预览并明确确认重新生成，旧的未使用码将失效。');
      }
    } finally {
      if (currentRequest.current === controller && mounted.current) {
        operation.current = null;
        setBusy(null);
      }
    }
  };

  const revoke = async () => {
    if (!result || revoked || operation.current) return;
    const controller = new AbortController();
    currentRequest.current = controller;
    operation.current = 'revoke';
    setBusy('revoke');
    setConfirmAction(null);
    setError('');
    setNotice('');
    try {
      const data = await post<{ revokedCount: number }>('revoke-unused', { codeIds: result.items.map(item => item.codeId) }, controller.signal);
      if (!controller.signal.aborted && mounted.current) {
        setRevoked(true);
        setResult(value => value && ({ ...value, items: value.items.map(item => ({ ...item, code: '', command: '' })) }));
        setNotice(`已撤销 ${data.revokedCount} 个尚未使用的绑定码。已使用或已失效的码未变更，已有账号绑定不受影响。`);
      }
    } catch (reason) {
      if (!controller.signal.aborted && mounted.current) {
        setError(reason instanceof BindCodeApiError ? reason.message : '未能确认撤销结果，请检查网络后再次撤销；重复撤销不会影响已完成的绑定。');
      }
    } finally {
      if (currentRequest.current === controller && mounted.current) {
        operation.current = null;
        setBusy(null);
      }
    }
  };

  const copyCommand = async (item: IssuedCode) => {
    if (revoked || busy) return;
    setError('');
    try {
      await navigator.clipboard.writeText(item.command);
      if (mounted.current) setNotice(`已复制 ${item.name || item.studentNo} 的绑定命令`);
    } catch {
      if (mounted.current) setError('无法访问剪贴板，请选中该学生的命令手动复制');
    }
  };

  const skipped = result?.skipped ?? preview?.items.filter(item => !item.eligible) ?? [];
  return <dialog ref={dialog} className="registration-dialog class-bind-dialog" aria-labelledby="class-bind-title" aria-describedby="class-bind-description" onCancel={event => { event.preventDefault(); close(); }}>
    <header>
      <div><h2 id="class-bind-title">{result ? '班级绑定码已生成' : '按班级生成 Bot 绑定码'}</h2></div>
      <DialogCloseButton type="button" disabled={!!busy} aria-label="关闭绑定码窗口" onClick={close} />
    </header>
    <p id="class-bind-description" className="class-bind-description"><strong>{className || '未分班'}</strong> · 覆盖整班名单，不受搜索或分页影响。每位学生使用自己的码，在机器人私聊发送 <code>/moyin bind 绑定码</code>。</p>
    {loading && <p role="status">正在核对全班名单及账号…</p>}
    {preview && <>
      <div className="class-bind-summary" aria-label="班级发码统计">
        <span>名单 <strong>{preview.total}</strong> 人</span><span>可发码 <strong>{preview.eligibleCount}</strong> 人</span><span>跳过 <strong>{preview.skippedCount}</strong> 人</span>
      </div>
      <p className="class-bind-warning">绑定码未使用前长期有效，成功绑定一次后失效。确认生成将使这 {preview.eligibleCount} 名学生原有的未使用码失效（当前共 {preview.existingCodeCount} 个）。</p>
      {!!preview.existingBindingCount && <p className="registration-hint">可发码学生已有 {preview.existingBindingCount} 条 Bot 绑定。可用于绑定其他平台，因此仍会生成新码；已有绑定不会被解除。</p>}
      {!!preview.items.length && <div className="class-bind-table" tabIndex={0} role="region" aria-label="整班发码预览">
        <table><thead><tr><th>学号</th><th>姓名</th><th>发码状态</th><th>旧未使用码</th><th>已有绑定</th></tr></thead><tbody>
          {preview.items.map((item, index) => <tr key={`${item.studentNo}-${index}`}>
            <td>{item.studentNo || '—'}</td><td>{item.name || '—'}</td><td>{item.eligible ? '可生成' : `跳过：${item.reason || '不符合条件'}`}</td><td>{item.existingCodeCount}</td><td>{item.bindingCount}</td>
          </tr>)}
        </tbody></table>
      </div>}
      {!preview.eligibleCount && <p className="registration-hint">当前没有可发码学生。请先补全名单、注册学生账号，并确保姓名一致和账号正常。</p>}
    </>}
    {result && <>
      <div className="class-bind-summary"><span>生成 <strong>{result.issuedCount}</strong> 个</span><span>跳过 <strong>{result.skippedCount}</strong> 人</span><span>{revoked ? '本次未使用码已撤销' : '使用一次后失效'}</span></div>
      {!revoked && <p className="class-bind-warning">请先下载 CSV 或逐人保存。原码只在本窗口展示，关闭或刷新后不能找回；请将每条命令单独交给对应学生。</p>}
      <div className="class-bind-table" tabIndex={0} role="region" aria-label="本次绑定码结果">
        <table><thead><tr><th>学号</th><th>姓名</th><th>绑定码</th><th>私聊命令</th><th>操作</th></tr></thead><tbody>
          {result.items.map(item => <tr key={item.codeId}>
            <td>{item.studentNo}</td><td>{item.name}</td><td><code>{revoked ? '已隐藏' : item.code}</code></td><td><code>{revoked ? '已隐藏' : item.command}</code></td>
            <td><button type="button" disabled={revoked || !!busy} aria-label={`复制 ${item.name} ${item.studentNo} 的绑定命令`} onClick={() => void copyCommand(item)}>复制命令</button></td>
          </tr>)}
        </tbody></table>
      </div>
      {!!skipped.length && <details className="class-bind-skipped"><summary>查看 {skipped.length} 位跳过的学生</summary><ul>{skipped.map((item, index) => <li key={`${item.studentNo}-${index}`}>{item.studentNo || '无学号'} · {item.name || '无姓名'}：{item.reason || '不符合条件'}</li>)}</ul></details>}
    </>}
    {error && <p role="alert" className="user-admin-error">{error}</p>}
    {notice && <p role="status" className="class-bind-notice">{notice}</p>}
    {confirmAction && <div className="class-bind-confirm" role="group" aria-label={confirmAction === 'close' ? '关闭前确认' : '撤销前确认'}>
      <p>{confirmAction === 'close' ? '确认已保存需要的绑定码？关闭后无法再次查看明文。' : '撤销本次尚未使用的绑定码？已完成的账号绑定不受影响。已下载的 CSV 不会自动更新。'}</p>
      <div><button type="button" onClick={() => setConfirmAction(null)}>{confirmAction === 'close' ? '返回保存' : '取消'}</button><button type="button" className={confirmAction === 'revoke' ? 'danger' : 'primary-action'} onClick={() => { if (confirmAction === 'close') onClose(); else void revoke(); }}>{confirmAction === 'close' ? '已保存，关闭' : '确认撤销未使用码'}</button></div>
    </div>}
    {!confirmAction && <footer>
      {result ? <>
        <button type="button" disabled={revoked || !!busy} onClick={() => { downloadCsv(result); setNotice('已发起 CSV 下载，请确认文件已保存。'); }}>下载 CSV</button>
        <button type="button" className="danger" disabled={revoked || !!busy} onClick={() => setConfirmAction('revoke')}>{busy === 'revoke' ? '撤销中…' : '撤销本次未使用码'}</button>
        <DialogCloseButton disabled={!!busy} onClick={close} />
      </> : <>
        {!preview && !loading && <button type="button" disabled={!!busy} onClick={() => void loadPreview()}>重新预览</button>}
        <button type="button" disabled={!!busy} onClick={close}>取消</button>
        <button type="button" className="primary-action" disabled={loading || !!busy || !preview?.eligibleCount} onClick={() => void issue()}>{busy === 'issue' ? '生成中，请稍候…' : `确认生成${preview ? ` ${preview.eligibleCount} 个` : ''}`}</button>
      </>}
    </footer>}
  </dialog>;
}
