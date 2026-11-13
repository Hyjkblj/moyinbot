import { useEffect, useMemo, useState } from "react";

import { parseFlowRoster, type FlowRosterParseResult } from "../../utils/roster";
import {
  workflowApi,
  type FlowRoster,
  type FlowRosterEntry,
  type FlowRosterClass,
} from "./api";

export function FlowRosterDialog({
  flowId,
  onClose,
  onRosterChange,
}: {
  flowId: string;
  onClose: () => void;
  onRosterChange: (roster: FlowRoster) => void;
}) {
  const [roster, setRoster] = useState<FlowRoster | null>(null);
  const [parsed, setParsed] = useState<FlowRosterParseResult | null>(null);
  const [fileName, setFileName] = useState("");
  const [selectedIds, setSelectedIds] = useState<number[]>([]);
  const [confirmingBatch, setConfirmingBatch] = useState(false);
  const [query, setQuery] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [confirmingEntryId, setConfirmingEntryId] = useState<number | null>(null);
  const [classes, setClasses] = useState<FlowRosterClass[]>([]);
  const [selectedClasses, setSelectedClasses] = useState<string[]>([]);
  const [classQuery, setClassQuery] = useState("");
  const [classesLoading, setClassesLoading] = useState(true);
  const [classError, setClassError] = useState("");
  const [classReload, setClassReload] = useState(0);
  const [hasRosterChanges, setHasRosterChanges] = useState(false);
  const [confirmingClose, setConfirmingClose] = useState(false);

  useEffect(() => {
    let cancelled = false;
    workflowApi
      .getRoster(flowId)
      .then((value) => {
        if (!cancelled) setRoster(value);
      })
      .catch((reason: Error) => {
        if (!cancelled) setError(reason.message);
      });
    return () => {
      cancelled = true;
    };
  }, [flowId]);

  useEffect(() => {
    let cancelled = false;
    setClassesLoading(true);
    setClasses([]);
    setSelectedClasses([]);
    setClassError("");
    workflowApi.getRosterClasses(flowId)
      .then(value => { if (!cancelled) setClasses(value.classes); })
      .catch((reason: Error) => { if (!cancelled) setClassError(reason.message); })
      .finally(() => { if (!cancelled) setClassesLoading(false); });
    return () => { cancelled = true; };
  }, [flowId, classReload]);

  const visibleClasses = useMemo(() => classes.filter(item =>
    item.className.toLowerCase().includes(classQuery.trim().toLowerCase()),
  ), [classes, classQuery]);

  const visibleEntries = useMemo(() => {
    const normalizedQuery = query.trim().toLowerCase();
    const active = (roster?.entries ?? []).filter((entry) => entry.status === "active");
    if (!normalizedQuery) return active;
    return active.filter(
      (entry) =>
        entry.name.toLowerCase().includes(normalizedQuery) ||
        entry.studentNo.toLowerCase().includes(normalizedQuery),
    );
  }, [query, roster]);

  const selectedEntries = visibleEntries.filter((entry) => selectedIds.includes(entry.id));
  const allSelected = visibleEntries.length > 0 && selectedEntries.length === visibleEntries.length;
  const toggleEntry = (id: number) => {
    setConfirmingBatch(false);
    setSelectedIds((current) => current.includes(id) ? current.filter((value) => value !== id) : [...current, id]);
  };
  const revokeSelected = async () => {
    if (busy || !selectedEntries.length) return;
    setBusy(true); setError(""); setNotice("");
    try {
      const next = await workflowApi.revokeRosterEntries(flowId, selectedEntries.map((entry) => entry.id));
      setRoster(next); onRosterChange(next); setHasRosterChanges(true);
      setNotice(`已移除 ${selectedEntries.length} 名学生的流程访问权限`);
      setSelectedIds([]); setConfirmingBatch(false); setConfirmingEntryId(null);
    } catch (reason) { setError(reason instanceof Error ? reason.message : "批量移除失败"); }
    finally { setBusy(false); }
  };

  const requestClose = () => {
    if (busy) return;
    if (!hasRosterChanges) {
      onClose();
      return;
    }
    setConfirmingClose(true);
  };

  const selectFile = async (file: File | null) => {
    if (!file) return;
    setBusy(true);
    setError("");
    setNotice("");
    setFileName(file.name);
    try {
      setParsed(await parseFlowRoster(file));
    } catch {
      setParsed(null);
      setError("名单解析失败，请确认文件为有效的 Excel 或 CSV 文件");
    } finally {
      setBusy(false);
    }
  };

  const importEntries = async () => {
    if (!parsed || parsed.entries.length === 0 || parsed.errors.length > 0) return;
    setBusy(true);
    setError("");
    try {
      const next = await workflowApi.importRoster(flowId, {
        entries: parsed.entries,
        sourceFileName: fileName,
      });
      setRoster(next);
      setSelectedIds([]);
      setConfirmingBatch(false);
      onRosterChange(next);
      setHasRosterChanges(true);
      setParsed(null);
      setFileName("");
      setNotice(
        `导入完成：新增 ${next.summary.added}，更新 ${next.summary.updated}，恢复 ${next.summary.restored}`,
      );
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "名单导入失败");
    } finally {
      setBusy(false);
    }
  };

  const addClassEntries = async () => {
    if (busy || classesLoading || !selectedClasses.length) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const next = await workflowApi.importRosterClasses(flowId, selectedClasses);
      setRoster(next);
      setSelectedIds([]);
      setConfirmingBatch(false);
      onRosterChange(next);
      setHasRosterChanges(true);
      setSelectedClasses([]);
      setNotice(`班级名单已添加：新增 ${next.summary.added}，更新 ${next.summary.updated}，恢复 ${next.summary.restored}；已有学生不会重复添加`);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "添加班级学生失败");
      setClassReload(value => value + 1);
    } finally {
      setBusy(false);
    }
  };

  const revokeEntry = async (entry: FlowRosterEntry) => {
    setBusy(true);
    setError("");
    try {
      const next = await workflowApi.revokeRosterEntry(flowId, entry.id);
      setRoster(next);
      setSelectedIds([]);
      setConfirmingBatch(false);
      onRosterChange(next);
      setHasRosterChanges(true);
      setConfirmingEntryId(null);
      setNotice(`已移除 ${entry.name}（${entry.studentNo}）的流程访问权限`);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "移除失败");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flow-roster-backdrop" onMouseDown={requestClose}>
      <section className="flow-roster-dialog" role="dialog" aria-modal="true" aria-labelledby="flow-roster-title" onMouseDown={(event) => event.stopPropagation()}>
        <header>
          <div>
            <p>流程访问控制</p>
            <h2 id="flow-roster-title">学生名单</h2>
          </div>
          <button
            aria-label="关闭学生名单"
            disabled={busy || confirmingClose}
            onClick={requestClose}
          >
            ×
          </button>
        </header>

        <div className="flow-roster-scroll">
          <section className="flow-roster-class-picker" aria-labelledby="flow-roster-classes-title" aria-busy={classesLoading}>
            <div className="flow-roster-class-heading">
              <div>
                <h3 id="flow-roster-classes-title">按班级添加</h3>
                <p>从系统班级中选择已注册且启用的学生，追加到当前流程名单。</p>
              </div>
              <button type="button" disabled={busy || classesLoading || confirmingClose}
                onClick={() => setClassReload(value => value + 1)}>刷新班级</button>
            </div>
            <label className="flow-roster-class-search">查找班级
              <input type="search" value={classQuery} placeholder="输入班级名称"
                disabled={busy || confirmingClose} onChange={event => setClassQuery(event.target.value)} />
            </label>
            <fieldset className="flow-roster-class-options" disabled={busy || classesLoading || confirmingClose}>
              <legend>选择班级（可多选）</legend>
              {visibleClasses.map(item => (
                <label key={item.className}>
                  <input type="checkbox" checked={selectedClasses.includes(item.className)}
                    disabled={selectedClasses.length >= 100 && !selectedClasses.includes(item.className)}
                    onChange={() => setSelectedClasses(current => current.includes(item.className)
                      ? current.filter(name => name !== item.className) : [...current, item.className])} />
                  <span>{item.className}</span><small>{item.studentCount} 人</small>
                </label>
              ))}
              {classesLoading ? <p role="status">正在读取有效班级…</p>
                : !classError && !classes.length ? <p>暂无包含有效学生的班级，请确认班级名单已维护且学生已注册。</p>
                  : !classError && !visibleClasses.length ? <p>没有匹配的班级</p> : null}
            </fieldset>
            {classError ? <p className="flow-roster-message error" role="alert">{classError}，请刷新班级后重试。</p> : null}
            <div className="flow-roster-class-actions">
              <span>已选 {selectedClasses.length} 个班级 · 每次最多 100 个班级、5000 人</span>
              <button className="primary-action" type="button"
                disabled={busy || classesLoading || confirmingClose || !selectedClasses.length}
                onClick={() => void addClassEntries()}>{busy ? "正在处理…" : "添加所选班级学生"}</button>
            </div>
          </section>

          <div className="flow-roster-import">
            <label>
              <input
                accept=".xlsx,.csv"
                disabled={busy || confirmingClose}
                onChange={(event) => void selectFile(event.target.files?.[0] ?? null)}
                type="file"
              />
              选择 Excel 名单
            </label>
            <div>
              <strong>{fileName || "未选择文件"}</strong>
              <small>自动识别姓名、学号；班级列不参与权限判断</small>
            </div>
            <button
              className="primary-action"
              disabled={
                busy ||
                confirmingClose ||
                !parsed ||
                parsed.entries.length === 0 ||
                parsed.errors.length > 0
              }
              onClick={() => void importEntries()}
            >
              导入名单
            </button>
          </div>

          {parsed ? (
            <div className={`flow-roster-preview ${parsed.errors.length ? "has-error" : ""}`}>
              <span>识别 {parsed.entries.length} 名学生</span>
              <span>姓名列：{parsed.columns.姓名 || "未识别"}</span>
              <span>学号列：{parsed.columns.学号 || "未识别"}</span>
              {parsed.errors.slice(0, 6).map((message) => <em key={message}>{message}</em>)}
              {parsed.errors.length > 6 ? <em>另有 {parsed.errors.length - 6} 项错误</em> : null}
            </div>
          ) : null}
          {error ? <p className="flow-roster-message error" role="alert">{error}</p> : null}
          {notice ? <p className="flow-roster-message" role="status">{notice}</p> : null}

          <div className="flow-roster-toolbar">
            <div>
              <strong>{roster?.activeCount ?? 0}</strong><span>有效</span>
              <span>已选 {selectedEntries.length} 人</span>
              {confirmingBatch ? <span className="flow-roster-confirm"><button disabled={busy || confirmingClose} onClick={() => setConfirmingBatch(false)}>取消</button><button disabled={busy || confirmingClose || !selectedEntries.length} onClick={() => void revokeSelected()}>确认移除 {selectedEntries.length} 人</button></span> : <button className="flow-roster-bulk-remove" disabled={busy || confirmingClose || !selectedEntries.length} onClick={() => { setConfirmingEntryId(null); setConfirmingBatch(true); }}>批量移除</button>}
            </div>
            <input
              aria-label="搜索学生名单"
              disabled={busy || confirmingClose}
              onChange={(event) => { setQuery(event.target.value); setSelectedIds([]); setConfirmingBatch(false); }}
              placeholder="搜索姓名或学号"
              value={query}
            />
          </div>
          <div className="flow-roster-table-wrap">
            <table className="flow-roster-table">
              <thead><tr><th className="flow-roster-selection"><input type="checkbox" aria-label="全选当前筛选结果" disabled={busy || confirmingClose || !visibleEntries.length} checked={allSelected} ref={(input) => { if (input) input.indeterminate = selectedEntries.length > 0 && !allSelected; }} onChange={() => { setConfirmingBatch(false); setSelectedIds(allSelected ? [] : visibleEntries.map((entry) => entry.id)); }} /></th><th>学号</th><th>姓名</th><th>状态</th><th>操作</th></tr></thead>
              <tbody>
                {visibleEntries.map((entry) => (
                  <tr key={entry.id}>
                    <td className="flow-roster-selection"><input type="checkbox" aria-label={`选择 ${entry.name}（${entry.studentNo}）`} checked={selectedIds.includes(entry.id)} disabled={busy || confirmingClose} onChange={() => toggleEntry(entry.id)} /></td>
                    <td>{entry.studentNo}</td>
                    <td>{entry.name}</td>
                    <td><span className={`roster-status ${entry.status}`}>{entry.status === "active" ? "有效" : "已移除"}</span></td>
                    <td>
                      {entry.status === "active" ? (
                        confirmingEntryId === entry.id ? (
                          <span className="flow-roster-confirm">
                            <button
                              disabled={busy || confirmingClose}
                              onClick={() => setConfirmingEntryId(null)}
                            >
                              取消
                            </button>
                            <button
                              disabled={busy || confirmingClose}
                              onClick={() => void revokeEntry(entry)}
                            >
                              确认移除
                            </button>
                          </span>
                        ) : (
                          <button
                            disabled={busy || confirmingClose}
                            onClick={() => { setConfirmingBatch(false); setConfirmingEntryId(entry.id); }}
                          >
                            移除
                          </button>
                        )
                      ) : "-"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            {!roster ? <p>正在读取名单</p> : null}
            {roster && visibleEntries.length === 0 ? <p>暂无匹配学生</p> : null}
          </div>
        </div>
        {confirmingClose ? (
          <section aria-modal="true" aria-label="关闭名单核对" className="flow-roster-close-review" role="alertdialog">
            <div className="flow-roster-close-review-card">
              <p><strong>名单变更已保存</strong><span>请确认是否完成核对。</span></p>
              <div className="flow-roster-close-review-actions">
                <button disabled={busy} onClick={() => setConfirmingClose(false)} type="button">继续核对</button>
                <button className="primary-action" disabled={busy} onClick={() => { if (!busy) onClose(); }} type="button">确认关闭</button>
              </div>
            </div>
          </section>
        ) : null}
      </section>
    </div>
  );
}
