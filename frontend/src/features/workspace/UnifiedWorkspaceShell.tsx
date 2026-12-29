import type { ReactNode } from "react";
import { StudentAccountMenu } from "../auth/StudentAccountMenu";
import { TeacherAccountMenu } from "../auth/TeacherAccountMenu";
import type { AccountSession } from "../auth/authApi";
import type { FlowView } from "./flowView";
import { uploadWorkspaceFile } from "../home/workspaceDrive";
import { PersonalDriveUploadButton } from "../home/PersonalDriveUploadButton";
import {
  UnifiedWorkspaceSidebar,
  WorkspaceSidebar,
  WorkspaceSidebarProvider,
} from "../home/WorkspaceSidebar";

export type WorkspaceSection = "flows" | "memory" | "templates" | "oss";

export function UnifiedWorkspaceShell({
  active,
  flowView,
  account,
  children,
  onNavigate,
  onFlowViewChange,
  onLogout,
  onPasswordChanged,
  onProfile,
  onCloudUploaded,
  onCreateFlow,
  unifiedDrive,
}: {
  active: WorkspaceSection;
  flowView: FlowView;
  account: AccountSession;
  children: ReactNode;
  onNavigate: (section: WorkspaceSection) => void;
  onFlowViewChange: (view: FlowView) => void;
  onLogout: () => void;
  onPasswordChanged: () => void;
  onProfile: () => void;
  onCloudUploaded: () => void;
  onCreateFlow: () => void;
  unifiedDrive: boolean;
}) {
  const role = account.accountType;
  const workspaceScope = [role, account.userId, account.userGeneration].filter(Boolean).join(":") || role;

  return <WorkspaceSidebarProvider scope={workspaceScope} className={role === "student" ? "home-page student-account-page student-workspace" : "home-page"}>
    <WorkspaceSidebar brandLabel="墨印" ariaLabel="统一工作台导航" className={role === "student" ? "student-account-sidebar" : ""}>
      <UnifiedWorkspaceSidebar active={active} flowView={flowView} onFlowViewChange={onFlowViewChange} onCreateFlow={onCreateFlow}
        onMyMemory={() => onNavigate("memory")}
        onWorkflowTemplates={() => onNavigate("templates")}
        onOssCloud={() => onNavigate("oss")} />
      {active === "oss" && (unifiedDrive || role === "teacher") && <div className="workspace-sidebar-actions">
        <PersonalDriveUploadButton onUploaded={onCloudUploaded} uploadFile={unifiedDrive ? uploadWorkspaceFile : undefined} />
      </div>}
      {role === "student"
        ? <StudentAccountMenu identity={account} onLogout={onLogout} onPasswordChanged={onPasswordChanged} onProfile={onProfile} />
        : <TeacherAccountMenu identity={account} onProfile={onProfile} />}
    </WorkspaceSidebar>
    {children}
  </WorkspaceSidebarProvider>;
}
