import { DialogCloseButton } from "../../components/ui/DialogCloseButton";
import { Check, FileSpreadsheet, UploadCloud } from "lucide-react";
import {
  MultiSelect, MultiSelectContent, MultiSelectEmpty, MultiSelectInput,
  MultiSelectItem, MultiSelectList, MultiSelectTrigger, MultiSelectValue,
} from "@hyjkblj/multi-select";
import "./rosterClassSelect.css";
import { useEffect, useMemo, useRef, useState } from "react";

import { parseFlowRoster, type FlowRosterParseResult } from "../../utils/roster";
import {
  workflowApi,
  type FlowRoster,
  type FlowRosterEntry,
  type FlowRosterClass,
  type FlowVisibility,
  type RosterTeacher,
} from "./api";

const MAX_ROSTER_FILE_BYTES = 8 * 1024 * 1024;

export function FlowRosterDialog({
  flowId,
  onClose,
  onRosterChange,
  visibility,
  onVisibilityChange,
}: {
  flowId: string;
  onClose: () => void;
  onRosterChange: (roster: FlowRoster) => void;
  visibility: FlowVisibility | null;
  onVisibilityChange: (value: FlowVisibility) => void;
}) {
  const importDialog = useRef<HTMLDialogElement>(null);
  const confirmDialog = useRef<HTMLDialogElement>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const importingClasses = useRef(false);
  const [readingFile, setReadingFile] = useState(false);
  const [importError, setImportError] = useState("");
  const [dragging, setDragging] = useState(false);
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
  const [rosterLoading, setRosterLoading] = useState(true);
  const [rosterError, setRosterError] = useState("");
  const [rosterReload, setRosterReload] = useState(0);
  const [teacherQuery, setTeacherQuery] = useState("");
  const [teachers, setTeachers] = useState<RosterTeacher[]>([]);
  const [teacherSearched, setTeacherSearched] = useState(false);

  const searchTeachers = async () => {
    if (busy || !teacherQuery.trim()) return;
    setBusy(true);
    setError("");
    setTeachers([]);
    setTeacherSearched(false);
    try {
      const result = await workflowApi.searchRosterTeachers(flowId, teacherQuery.trim());
      setTeachers(result.items);
      setTeacherSearched(true);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "读取教师失败");
    } finally {
      setBusy(false);
    }
  };

  const addTeacher = async (teacher: RosterTeacher) => {
    if (busy || rosterLoading) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const next = await workflowApi.addRosterTeachers(flowId, [teacher.id]);
      setRoster(next);
      onRosterChange(next);
      setTeachers(current => current.filter(item => item.id !== teacher.id));
      setTeacherSearched(false);
      setNotice(`已将 ${teacher.name} 加入接收名单`);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "添加教师失败");
    } finally {
      setBusy(false);
    }
  };

  const changeVisibility = async (next: "private" | "authenticated") => {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      const result = await workflowApi.setRosterVisibility(flowId, next);
      onVisibilityChange(result.visibility);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "保存可见范围失败");
    } finally {
      setBusy(false);
    }
  };

  useEffect(() => {
    let cancelled = false;
    setRosterLoading(true);
    setRosterError("");
    workflowApi
      .getRoster(flowId)
      .then((value) => {
        if (!cancelled) setRoster(value);
      })
      .catch((reason: Error) => {
        if (!cancelled) setRosterError(reason.message);
      })
      .finally(() => { if (!cancelled) setRosterLoading(false); });
    return () => {
      cancelled = true;
    };
  }, [flowId, rosterReload]);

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
  }, [flowId]);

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
      setRoster(next); onRosterChange(next);
      setNotice(`已移除 ${selectedEntries.length} 人的流程访问权限`);
      setSelectedIds([]); setConfirmingBatch(false); setConfirmingEntryId(null);
    } catch (reason) { setError(reason instanceof Error ? reason.message : "批量移除失败"); }
    finally { setBusy(false); }
  };

  const requestClose = () => {
    if (!busy && !confirmDialog.current?.open) onClose();
  };

  const selectFile = async (file: File | null) => {
    if (!file || busy) return;
    setParsed(null);
    setFileName(file.name);
    if (!/\.(xlsx|csv)$/i.test(file.name)) {
      setImportError("请选择 .xlsx 或 .csv 文件");
      return;
    }
    if (file.size > MAX_ROSTER_FILE_BYTES) {
      setImportError("文件大小不能超过 8 MB");
      return;
    }
    setReadingFile(true);
    setBusy(true);
    setImportError("");
    setNotice("");
    try {
      setParsed(await parseFlowRoster(file));
    } catch {
      setParsed(null);
      setImportError("名单解析失败，请确认文件为有效的 Excel 或 CSV 文件");
    } finally {
      setReadingFile(false);
      setBusy(false);
    }
  };

  const importEntries = async () => {
    if (busy || !parsed || parsed.entries.length === 0 || parsed.errors.length > 0) return;
    setBusy(true);
    setImportError("");
    setNotice("");
    try {
      const next = await workflowApi.importRoster(flowId, {
        entries: parsed.entries,
        sourceFileName: fileName,
      });
      setRoster(next);
      setSelectedIds([]);
      setConfirmingBatch(false);
      onRosterChange(next);
      setParsed(null);
      setFileName("");
      setQuery("");
      importDialog.current?.close();
      setNotice(
        `导入完成：新增 ${next.summary.added}，更新 ${next.summary.updated}，恢复 ${next.summary.restored}`,
      );
    } catch (reason) {
      setImportError(reason instanceof Error ? reason.message : "名单导入失败");
    } finally {
      setBusy(false);
    }
  };

  const addClassEntries = async (classNames: string[]) => {
    if (busy || importingClasses.current || rosterLoading || classesLoading || !classNames.length) return;
    importingClasses.current = true;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const next = await workflowApi.importRosterClasses(flowId, classNames);
      setRoster(next);
      setRosterError("");
      setSelectedIds([]);
      setConfirmingBatch(false);
      setConfirmingEntryId(null);
      onRosterChange(next);
      setSelectedClasses((current) => current.filter((name) => !classNames.includes(name)));
      setQuery("");
      setNotice(`班级名单已添加：新增 ${next.summary.added}，更新 ${next.summary.updated}，恢复 ${next.summary.restored}；已有学生不会重复添加`);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "添加班级学生失败");
    } finally {
      importingClasses.current = false;
      setBusy(false);
    }
  };

  const revokeEntry = async (entry: FlowRosterEntry) => {
    if (busy) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const next = await workflowApi.revokeRosterEntry(flowId, entry.id);
      setRoster(next);
      setSelectedIds([]);
      setConfirmingBatch(false);
      onRosterChange(next);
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
            <h2 id="flow-roster-title">接收名单</h2>
          </div>
          <DialogCloseButton
            aria-label="关闭接收名单"
            disabled={busy}
            onClick={requestClose} />
        </header>

        <div className="flow-roster-scroll">
          {error ? <p className="flow-roster-message error" role="alert">{error}</p> : null}
          {notice ? <p className="flow-roster-message" role="status">{notice}</p> : null}
          {rosterError && <div className="flow-roster-message error" role="alert">
            {rosterError} <button type="button" disabled={busy} onClick={() => setRosterReload(value => value + 1)}>重新读取名单</button>
          </div>}
          <section className="flow-roster-class-picker" aria-labelledby="flow-roster-classes-title" aria-busy={classesLoading}>
            <div className="flow-roster-class-heading">
              <div>
                <h3 id="flow-roster-classes-title">按班级添加</h3>
              </div>
            </div>
            <MultiSelect value={selectedClasses} onValueChange={(nextClasses) => {
              if (importingClasses.current) return;
              const addedClasses = nextClasses.filter((name) => !selectedClasses.includes(name));
              setSelectedClasses(nextClasses);
              if (addedClasses.length) void addClassEntries(addedClasses);
            }}
              query={classQuery} onQueryChange={setClassQuery}
              disabled={busy || rosterLoading || classesLoading || !!classError || !classes.length}
              labels={{ removeValue: "移除 {label}" }}>
              <MultiSelectTrigger>
                <MultiSelectValue placeholder="选择班级" />
                <MultiSelectInput aria-label="搜索班级" />
              </MultiSelectTrigger>
              <MultiSelectContent>
                <MultiSelectList ariaLabel="班级">
                  {classes.map(item => (
                    <MultiSelectItem key={item.className} value={item.className} textValue={item.className}
                      disabled={selectedClasses.length >= 100 && !selectedClasses.includes(item.className)}>
                      {item.className}（{item.studentCount} 人）
                    </MultiSelectItem>
                  ))}
                </MultiSelectList>
                <MultiSelectEmpty>没有匹配的班级</MultiSelectEmpty>
              </MultiSelectContent>
            </MultiSelect>
            {classesLoading ? <p role="status">正在读取有效班级…</p>
              : !classError && !classes.length ? <p>暂无包含有效学生的班级，请确认学生已注册。</p> : null}
            {classError ? <p className="flow-roster-message error" role="alert">{classError}</p> : null}
            <div className="flow-roster-class-actions">
              <span aria-live="polite">已选 {selectedClasses.length} 个班级{selectedClasses.length === 100 ? "（已达单次上限）" : ""}</span>
              <button className="primary-action" type="button"
                disabled={busy || rosterLoading || classesLoading || !selectedClasses.length}
                onClick={() => void addClassEntries(selectedClasses)}>{busy ? "正在添加…" : "重试导入"}</button>
            </div>
          </section>

          <section className="flow-roster-class-picker" aria-labelledby="flow-roster-teachers-title">
            <h3 id="flow-roster-teachers-title">选择教师</h3>
            <form onSubmit={event => { event.preventDefault(); void searchTeachers(); }}>
              <input aria-label="教师姓名或工号" placeholder="输入完整姓名或工号" maxLength={64}
                disabled={busy} value={teacherQuery} onChange={event => {
                  setTeacherQuery(event.target.value);
                  setTeachers([]);
                  setTeacherSearched(false);
                }} />
              <button type="submit" disabled={busy || !teacherQuery.trim()}>搜索</button>
            </form>
            {teachers.map(teacher => (
              <button key={teacher.id} type="button" disabled={busy || rosterLoading}
                onClick={() => void addTeacher(teacher)}>添加 {teacher.name}（工号尾号 {teacher.accountHint}）</button>
            ))}
            {teacherSearched && !teachers.length && <p role="status">没有匹配的有效教师账号</p>}
          </section>

          <section className="flow-roster-class-picker">
            <label>流程可见范围
              <select disabled={busy || visibility === null} value={visibility ?? ""}
                onChange={event => {
                  const next = event.target.value;
                  if (next === "private" || next === "authenticated") void changeVisibility(next);
                }}>
                {visibility === null && <option value="">正在读取</option>}
                <option value="private">私有</option>
                {visibility === "organization" && <option value="organization">选中组织可见</option>}
                <option value="authenticated">所有人可见</option>
              </select>
            </label>
            <p>发布后，已登录用户可以在教务流程中查看公开流程。接收名单和个人进度仅发布者可查。</p>
          </section>

          <section aria-labelledby="flow-roster-list-title">
            <div className="flow-roster-toolbar">
              <div>
                <h3 id="flow-roster-list-title">当前名单</h3>
                {selectedEntries.length > 0 && <span>已选 {selectedEntries.length} 人</span>}
                {confirmingBatch ? <span className="flow-roster-confirm"><button disabled={busy} onClick={() => setConfirmingBatch(false)}>取消</button><button disabled={busy || !selectedEntries.length} onClick={() => void revokeSelected()}>确认移除 {selectedEntries.length} 人</button></span> : <button className="flow-roster-bulk-remove" disabled={busy || !selectedEntries.length} onClick={() => { setConfirmingEntryId(null); setConfirmingBatch(true); }}>批量移除</button>}
              </div>
              <div className="flow-roster-list-tools">
                <input
                  aria-label="搜索接收名单"
                  disabled={busy}
                  onChange={(event) => { setQuery(event.target.value); setSelectedIds([]); setConfirmingBatch(false); }}
                  placeholder="搜索姓名、学号或工号"
                  value={query}
                />
                <button type="button" aria-haspopup="dialog" disabled={busy} onClick={() => importDialog.current?.showModal()}>导入表格</button>
              </div>
            </div>
            <div className="flow-roster-table-wrap">
              <table className="flow-roster-table">
                <thead><tr><th className="flow-roster-selection"><input type="checkbox" aria-label="全选当前筛选结果" disabled={busy || !visibleEntries.length} checked={allSelected} ref={(input) => { if (input) input.indeterminate = selectedEntries.length > 0 && !allSelected; }} onChange={() => { setConfirmingBatch(false); setSelectedIds(allSelected ? [] : visibleEntries.map((entry) => entry.id)); }} /></th><th>学号 / 工号</th><th>姓名</th><th>状态</th><th>操作</th></tr></thead>
                <tbody>
                  {visibleEntries.map((entry) => (
                    <tr key={entry.id}>
                      <td className="flow-roster-selection"><input type="checkbox" aria-label={`选择 ${entry.name}（${entry.studentNo}）`} checked={selectedIds.includes(entry.id)} disabled={busy} onChange={() => toggleEntry(entry.id)} /></td>
                      <td>{entry.studentNo}</td>
                      <td>{entry.name}</td>
                      <td><span className={`roster-status ${entry.status}`}>{entry.status === "active" ? "有效" : "已移除"}</span></td>
                      <td>
                        {entry.status === "active" ? (
                          confirmingEntryId === entry.id ? (
                            <span className="flow-roster-confirm">
                              <button
                                disabled={busy}
                                onClick={() => setConfirmingEntryId(null)}
                              >
                                取消
                              </button>
                              <button
                                disabled={busy}
                                onClick={() => void revokeEntry(entry)}
                              >
                                确认移除
                              </button>
                            </span>
                          ) : (
                            <button
                              disabled={busy}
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
              {rosterLoading ? <p role="status">正在读取名单…</p> : null}
              {roster && visibleEntries.length === 0 ? <div className="flow-roster-empty">
                <strong>{query.trim() ? "没有匹配的接收人" : "名单还没有接收人"}</strong>
                {query.trim() && <button type="button" onClick={() => setQuery("")}>清除搜索</button>}
              </div> : null}
            </div>
          </section>
        </div>
        <dialog ref={importDialog} className="flow-roster-upload-dialog" aria-labelledby="flow-roster-file-title"
          onCancel={event => { if (busy) event.preventDefault(); }}
          onClose={() => { setParsed(null); setFileName(""); setImportError(""); setDragging(false); }}>
          <header>
            <h3 id="flow-roster-file-title">导入表格</h3>
            <DialogCloseButton type="button" aria-label="关闭表格导入" disabled={busy} onClick={() => importDialog.current?.close()} />
          </header>
          {/* Board UI FileUpload adapted to local parsing and explicit roster confirmation. */}
          <div className={`flow-roster-upload-area${dragging ? " is-dragging" : ""}`}
            onDragOver={event => {
              event.preventDefault();
              event.dataTransfer.dropEffect = busy ? "none" : "copy";
              if (!busy) setDragging(true);
            }}
            onDragLeave={event => {
              if (!(event.relatedTarget instanceof Node) || !event.currentTarget.contains(event.relatedTarget)) setDragging(false);
            }}
            onDrop={event => {
              event.preventDefault();
              setDragging(false);
              if (busy || !event.dataTransfer.files.length) return;
              if (event.dataTransfer.files.length !== 1) {
                setParsed(null);
                setFileName("");
                setImportError("每次请拖入一个文件");
                return;
              }
              void selectFile(event.dataTransfer.files[0]);
            }}>
            <input ref={fileInput} type="file" hidden accept=".xlsx,.csv" disabled={busy}
              onChange={event => {
                const file = event.currentTarget.files?.[0] ?? null;
                event.currentTarget.value = "";
                void selectFile(file);
              }} />
            <button type="button" className="flow-roster-upload-target" disabled={busy}
              aria-label={fileName ? "更换名单文件" : "选择名单文件"}
              aria-describedby="flow-roster-upload-hint"
              onClick={() => fileInput.current?.click()}>
              <span className="flow-roster-upload-icon" aria-hidden="true">
                {parsed?.entries.length && !parsed.errors.length ? <Check size={20} />
                  : fileName ? <FileSpreadsheet size={20} /> : <UploadCloud size={20} />}
              </span>
              <strong>{fileName || "将名单文件拖到这里"}</strong>
              <span className="flow-roster-upload-action">
                {readingFile ? "正在读取表格…" : busy ? "正在导入名单…" : fileName ? "更换文件" : "选择文件"}
              </span>
              <small id="flow-roster-upload-hint">.xlsx 或 .csv，最大 8 MB，须包含姓名和学号。</small>
              {busy && (
                <svg className="flow-roster-upload-progress" aria-hidden="true">
                  <rect pathLength={100} />
                </svg>
              )}
            </button>
            {busy && <span className="flow-roster-upload-status" role="status">
              {readingFile ? "正在读取表格" : "正在导入名单"}
            </span>}
          </div>
          {importError && <p className="flow-roster-message error" role="alert">{importError}</p>}
          {parsed ? (
            <div className={`flow-roster-preview ${parsed.errors.length ? "has-error" : ""}`}>
              <span>识别 {parsed.entries.length} 名学生</span>
              <span>姓名列：{parsed.columns.姓名 || "未识别"}</span>
              <span>学号列：{parsed.columns.学号 || "未识别"}</span>
              {parsed.errors.slice(0, 6).map((message) => <em key={message}>{message}</em>)}
              {parsed.errors.length > 6 ? <em>另有 {parsed.errors.length - 6} 项错误</em> : null}
            </div>
          ) : null}
          <footer className="flow-roster-footer">
            <button type="button" disabled={busy || rosterLoading || !parsed?.entries.length || !!parsed.errors.length}
              onClick={() => void importEntries()}>{busy ? "正在处理…" : "导入名单"}</button>
          </footer>
        </dialog>
        <dialog ref={confirmDialog} className="runtime-submit-confirm-dialog"
          aria-labelledby="flow-roster-confirm-title" aria-describedby="flow-roster-confirm-description"
          onKeyDown={event => event.stopPropagation()}
          onCancel={event => {
            event.preventDefault();
            event.stopPropagation();
            confirmDialog.current?.close();
          }}>
          <h3 id="flow-roster-confirm-title">确认接收名单</h3>
          <p className="runtime-submit-confirm-target">当前名单共 {roster?.entries.filter(entry => entry.status === "active").length ?? 0} 名有效接收人</p>
          <p id="flow-roster-confirm-description">请确认名单无误。名单变更已即时保存，确认后将关闭名单窗口。</p>
          <footer>
            <button type="button" autoFocus onClick={() => confirmDialog.current?.close()}>返回核对</button>
            <button className="primary-action" type="button" disabled={busy || rosterLoading || !!rosterError || !roster}
              onClick={() => {
                if (busy || rosterLoading || rosterError || !roster) return;
                confirmDialog.current?.close();
                onClose();
              }}>确认名单</button>
          </footer>
        </dialog>
        <footer className="flow-roster-footer">
          <button className="primary-action" type="button" aria-haspopup="dialog"
            disabled={busy || rosterLoading || !!rosterError || !roster}
            onClick={() => confirmDialog.current?.showModal()}>确认名单</button>
        </footer>
      </section>
    </div>
  );
}
