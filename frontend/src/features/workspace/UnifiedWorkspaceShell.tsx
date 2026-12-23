import type { ReactNode } from "react";
import { StudentAccountMenu } from "../auth/StudentAccountMenu";
import { TeacherAccountMenu } from "../auth/TeacherAccountMenu";
import type { AccountSession } from "../auth/authApi";
import { uploadWorkspaceFile } from "../home/workspaceDrive";
import { PersonalDriveUploadButton } from "../home/PersonalDriveUploadButton";
import {
  UnifiedWorkspaceSidebar,
  WorkspaceSidebar,
  WorkspaceSidebarProvider,
} from "../home/WorkspaceSidebar";

export type WorkspaceSection = "flows" | "memory" | "academic" | "templates" | "oss";

export function UnifiedWorkspaceShell({
  active,
  account,
  children,
  onNavigate,
  onLogout,
  onPasswordChanged,
  onProfile,
  onCloudUploaded,
  onCreateFlow,
  unifiedDrive,
}: {
  active: WorkspaceSection;
  account: AccountSession;
  children: ReactNode;
  onNavigate: (section: WorkspaceSection) => void;
  onLogout: () => void;
  onPasswordChanged: () => void;
  onProfile: () => void;
  onCloudUploaded: () => void;
  onCreateFlow: () => void;
  unifiedDrive: boolean;
}) {
  const role = account.accountType;

  return <WorkspaceSidebarProvider scope={role} className={role === "student" ? "home-page student-account-page student-workspace" : "home-page"}>
    <WorkspaceSidebar brandLabel="统一工作台" ariaLabel="统一工作台导航" className={role === "student" ? "student-account-sidebar" : ""}>
      <UnifiedWorkspaceSidebar active={active} onCreateFlow={active !== "academic" ? onCreateFlow : undefined}
        onMyFlows={() => onNavigate("flows")}
        onMyMemory={() => onNavigate("memory")}
        onAcademicFlow={() => onNavigate("academic")}
        onWorkflowTemplates={() => onNavigate("templates")}
        onOssCloud={() => onNavigate("oss")} />
      {active === "oss" && (unifiedDrive || role === "teacher") && <div className="workspace-sidebar-actions">
        <PersonalDriveUploadButton onUploaded={onCloudUploaded} uploadFile={unifiedDrive ? uploadWorkspaceFile : undefined} />
      </div>}
      {role === "student"
        ? <StudentAccountMenu identity={account} onLogout={onLogout} onPasswordChanged={onPasswordChanged} />
        : <TeacherAccountMenu identity={account} onProfile={onProfile} />}
    </WorkspaceSidebar>
    {children}
  </WorkspaceSidebarProvider>;
}
