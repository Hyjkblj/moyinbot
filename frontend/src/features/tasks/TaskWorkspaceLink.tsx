import { useEffect, useState } from "react";
import type { AuthRole } from "../auth/authApi";
import { DriveNavIcon } from "../home/DriveNavIcon";
import { taskApi } from "./taskApi";
import type { TaskAvailability } from "./taskApi";

export function TaskWorkspaceLink({ account }: { account: AuthRole }) {
  const [availability, setAvailability] = useState<TaskAvailability | null>(null);
  useEffect(() => {
    let active = true;
    void taskApi.availability().then(result => {
      if (active) setAvailability(result);
    }).catch(() => {});
    return () => { active = false; };
  }, []);
  if (!availability?.enabled) return null;
  const links = <>
    <button type="button" onClick={() => window.location.assign("/tasks?from=" + account)} title="收发任务">
      <DriveNavIcon kind="tasks" /><span className="workspace-sidebar-label">收发任务</span>
    </button>
    {availability.driveEnabled &&
      <button type="button" onClick={() => window.location.assign("/drive?from=" + account)} title="个人云盘">
        <DriveNavIcon kind="cloud" /><span className="workspace-sidebar-label">个人云盘</span>
      </button>}
    {availability.memoryEnabled &&
      <button type="button" onClick={() => window.location.assign("/memory?from=" + account)} title="我的记忆">
        <DriveNavIcon kind="memory" /><span className="workspace-sidebar-label">我的记忆</span>
      </button>}
  </>;
  return account === "student" ? <nav className="drive-nav" aria-label="统一工作台入口">{links}</nav> : links;
}
