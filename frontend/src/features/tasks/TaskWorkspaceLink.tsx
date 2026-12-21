import { useEffect, useState } from "react";
import type { AuthRole } from "../auth/authApi";
import { DriveNavIcon } from "../home/DriveNavIcon";
import { taskApi } from "./taskApi";

export function TaskWorkspaceLink({ account }: { account: AuthRole }) {
  const [enabled, setEnabled] = useState(false);
  useEffect(() => {
    let active = true;
    void taskApi.availability().then(result => {
      if (active) setEnabled(result.enabled);
    }).catch(() => {});
    return () => { active = false; };
  }, []);
  if (!enabled) return null;
  const link = <button type="button" onClick={() => window.location.assign("/tasks?from=" + account)} title="收发任务">
    <DriveNavIcon kind="tasks" /><span className="workspace-sidebar-label">收发任务</span>
  </button>;
  return account === "student" ? <nav className="drive-nav" aria-label="收发任务入口">{link}</nav> : link;
}
