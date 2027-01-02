import { useStudentPresence } from "./features/auth/useStudentPresence";
import { ExportTasksProvider } from "./features/academic-flow/ExportTasks";
import { mapServerFlow } from "./features/academic-flow/flowMapping";
import { RequiredPhoneBinding } from "./features/auth/SmsPasswordRecovery";
import { ProfilePage } from "./features/auth/ProfilePage";
import { ModelCardsAdminPage } from "./features/admin/ModelCardsAdminPage";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { AcademicFlowDesigner } from "./features/academic-flow/AcademicFlowDesigner";
import { createAcademicProcess } from "./features/academic-flow/academicFlowData";
import {
  ApiError,
  workflowApi,
  type ServerFlow,
  type WorkflowGroup,
} from "./features/academic-flow/api";
import { WorkflowTemplatesPage } from "./features/academic-flow/WorkflowTemplatesPage";
import { StudentRuntimePage } from "./features/academic-flow/StudentRuntimePage";
import type { RuntimeFlowInstance } from "./features/academic-flow/runtimeTypes";
import { SystemAdminCenter, type AdminSection } from "./features/admin/SystemAdminCenter";
import { FillView, SettingsView, StatsView } from "./features/collection/CollectionViews";
import { EditView } from "./features/editor/EditView";
import { AcademicFlowView } from "./features/home/HomeView";
import { OssMaterialLibraryView } from "./features/home/OssMaterialLibraryView";
import { TopBar } from "./features/workspace/TopBar";
import { LoginView, PasswordChangeView, PasswordResetView } from "./features/auth/AuthViews";
import { AuthPortal } from "./features/auth/AuthPortal";
import { SmsPasswordRecovery } from "./features/auth/SmsPasswordRecovery";
import { StudentAccountPage } from "./features/auth/StudentAccountPage";
import { taskApi } from "./features/tasks/taskApi";
import { WorkspaceSidebarTrigger } from "./features/home/WorkspaceSidebar";
import { StudentPasswordChangeForm } from "./features/auth/StudentPasswordChangeForm";
import { TeacherInvitationRegistrationPage } from "./features/auth/TeacherInvitationRegistrationPage";
import { authApi, AuthApiError, type AccountSession, type AuthIdentity, type AuthRole } from "./features/auth/authApi";
import { initialAccounts, initialStudents } from "./data/mockData";
import type {
  AcademicProcess,
  DraftStudent,
  Screen,
  Student,
  StudentAccount,
  Tab,
} from "./types";
import { makeFileName } from "./utils/fileName";
import { UnifiedWorkspaceShell, type WorkspaceSection } from "./features/workspace/UnifiedWorkspaceShell";
import type { FlowView } from "./features/workspace/flowView";

type AppRoute = {
  processId: string | null;
  screen: Screen;
  studentInstanceId: string | null;
  authRole: AuthRole;
  teacherInvitationToken: string | null;
};

function canonicalizeLegacyAuthPath() {
  const role = new URLSearchParams(window.location.search).get("role") === "teacher"
    ? "teacher"
    : "student";
  let target: string | null = null;
  if (window.location.pathname === "/auth/login") {
    target = role === "teacher" ? "/login?role=teacher" : "/login";
  } else if (window.location.pathname === "/teacher/login") {
    // 教师登录已并入 /login，旧地址保留为跳转，避免书签和历史链接失效。
    target = "/login?role=teacher";
  } else if (window.location.pathname === "/auth/register") {
    target = role === "teacher"
      ? "/login?role=teacher&notice=invitation-required"
      : "/student/register";
  } else if (window.location.pathname === "/auth/forgot-password") {
    target = role === "teacher" ? "/teacher/forgot-password" : "/student/forgot-password";
  }
  if (target !== null) window.history.replaceState(null, "", target);
}

function getRouteFromPathname(): AppRoute {
  canonicalizeLegacyAuthPath();
  if (window.location.pathname === "/") {
    window.history.replaceState(null, "", "/login");
  }
  const legacySection = new Map([
    ["/student", "flows"], ["/academic-flow", "academic"], ["/workflow-templates", "templates"],
    ["/materials", "oss"], ["/tasks", "flows"], ["/drive", "oss"], ["/memory", "memory"],
  ]).get(window.location.pathname.replace(/\/$/, ""));
  if (legacySection) {
    const query = new URLSearchParams(window.location.search);
    query.set("section", legacySection);
    query.delete("from");
    window.history.replaceState(null, "", "/workspace?" + query);
  }
  const academicFlowMatch = window.location.pathname.match(/^\/academic-flow\/([^/]+)$/);
  if (academicFlowMatch) {
    window.history.replaceState(null, "", `/workspace?section=flows&view=created&flowId=${academicFlowMatch[1]}`);
  }
  const pathname = window.location.pathname;
  const base = {
    processId: null,
    studentInstanceId: null,
    teacherInvitationToken: null,
  };
  if (pathname === "/workspace") {
    const query = new URLSearchParams(window.location.search);
    const requested = query.get("section");
    let section = requested === "memory" || requested === "academic" || requested === "templates" || requested === "oss"
      ? requested : "flows";
    if (section === "academic") {
      section = "flows";
      query.set("section", "flows");
      query.set("view", "created");
      window.history.replaceState(null, "", "/workspace?" + query);
    }
    const view: FlowView = query.get("view") === "created" ? "created" : "received";
    const runtimeId = section === "flows" && view === "received" ? query.get("instanceId") : null;
    const screen = runtimeId ? "academicFlowStudentRuntime"
      : section === "memory" || (section === "flows" && view === "received") ? "studentHome"
        : section === "templates" ? "workflowTemplates"
          : section === "flows" && view === "created" ? (query.has("flowId") ? "academicFlowDetail" : "academicFlow")
            : "home";
    return {
      ...base,
      processId: screen === "academicFlowDetail" ? query.get("flowId") : null,
      studentInstanceId: runtimeId,
      authRole: "student",
      screen,
    };
  }
  if (pathname === "/login") {
    // 学生与教师共用 /login；?role=teacher 时按教师身份渲染同一个登录页。
    const roleParam = new URLSearchParams(window.location.search).get("role");
    return {
      ...base,
      authRole: roleParam === "teacher" ? "teacher" : "student",
      screen: "authLogin",
    };
  }
  if (pathname === "/student/register") {
    return { ...base, authRole: "student", screen: "authRegister" };
  }
  if (pathname === "/student/forgot-password") {
    return { ...base, authRole: "student", screen: "authForgot" };
  }
  if (pathname === "/teacher/forgot-password") {
    return { ...base, authRole: "teacher", screen: "authForgot" };
  }
  const teacherInvitationMatch = pathname.match(/^\/teacher\/invitations\/([^/]+)$/);
  if (teacherInvitationMatch) {
    return {
      ...base,
      authRole: "teacher",
      screen: "teacherInvitation",
      teacherInvitationToken: decodeURIComponent(teacherInvitationMatch[1]),
    };
  }
  if (pathname === "/student/change-password") {
    return { ...base, authRole: "student", screen: "studentChangePassword" };
  }
  if (pathname === "/profile") {
    return { ...base, authRole: "teacher", screen: "profile" };
  }
  if (pathname === "/admin/models") {
    return { ...base, authRole: "teacher", screen: "adminModels" };
  }
  if (pathname === "/admin/database") {
    return { ...base, authRole: "teacher", screen: "adminDatabase" };
  }
  if (pathname === "/admin/users") {
    return { ...base, authRole: "teacher", screen: "adminUsers" };
  }
  if (pathname === "/admin/audit-scripts") {
    return { ...base, authRole: "teacher", screen: "adminAuditScripts" };
  }
  if (pathname === "/admin/group-flow-grants") {
    return { ...base, authRole: "teacher", screen: "adminGroupFlowGrants" };
  }
  if (pathname === "/admin/teacher-invitations") {
    return { ...base, authRole: "teacher", screen: "teacherInvitationsAdmin" };
  }

  const runtimeMatch = pathname.match(/^\/student\/flows\/([^/]+)$/);
  if (runtimeMatch) {
    return {
      ...base,
      authRole: "student",
      screen: "academicFlowStudentRuntime",
      studentInstanceId: decodeURIComponent(runtimeMatch[1]),
    };
  }

  return { ...base, authRole: "teacher", screen: "home" };
}

function pushAppPath(pathname: string) {
  if (`${window.location.pathname}${window.location.search}` !== pathname) {
    window.history.pushState(null, "", pathname);
  }
}

function loginDestination(path: string | null, role: AuthRole): string | null {
  if (!path) return null;
  let destination: URL;
  try { destination = new URL(path, window.location.origin); }
  catch { return null; }
  if (destination.origin !== window.location.origin) return null;
  if (destination.pathname === "/workspace") {
    const section = destination.searchParams.get("section");
    return ["flows", "memory", "academic", "templates", "oss"].includes(section ?? "flows")
      ? destination.pathname + destination.search : null;
  }
  if (["/profile", "/admin/users", "/admin/database", "/admin/teacher-invitations", "/admin/audit-scripts", "/admin/group-flow-grants", "/admin/models"].includes(destination.pathname)) {
    return destination.pathname + destination.search;
  }
  const known = role === "teacher"
    ? ["/academic-flow", "/materials", "/workflow-templates", "/profile", "/admin/users", "/admin/database", "/admin/teacher-invitations", "/admin/audit-scripts", "/admin/group-flow-grants", "/admin/models"].includes(destination.pathname) || /^\/academic-flow\/[A-Za-z0-9_-]+$/.test(destination.pathname)
    : ["/student", "/admin/models"].includes(destination.pathname) || /^\/student\/flows\/[A-Za-z0-9_-]+$/.test(destination.pathname);
  return known ? destination.pathname + destination.search : null;
}

function signInPath(role: AuthRole) {
  const query = new URLSearchParams();
  if (role === "teacher") query.set("role", "teacher");
  const next = loginDestination(window.location.pathname + window.location.search, role);
  if (next) query.set("next", next);
  return query.size ? `/login?${query}` : "/login";
}

const ADMIN_SECTIONS: Partial<Record<Screen, AdminSection>> = {
  adminUsers: "users",
  adminDatabase: "database",
  teacherInvitationsAdmin: "invitations",
  adminAuditScripts: "scripts",
  adminGroupFlowGrants: "groupGrants",
};

const STUDENT_AUTHENTICATED_SCREENS: Screen[] = [
  "academicFlowStudentRuntime",
  "studentChangePassword",
  "studentHome",
];

const TEACHER_AUTHENTICATED_SCREENS: Screen[] = [
  "profile",
  "workflowTemplates",
  "academicFlow",
  "academicFlowDetail",
  "adminDatabase",
  "adminUsers",
  "adminAuditScripts",
  "home",
  "teacherInvitationsAdmin",
  "workspace",
];

export function App() {
  const initialRoute = getRouteFromPathname();
  const [screen, setScreen] = useState<Screen>(initialRoute.screen);
  const [authRole, setAuthRole] = useState<AuthRole>(initialRoute.authRole);
  const [authReadyRole, setAuthReadyRole] = useState<AuthRole | null>(null);
  const authSessionRole = screen === "academicFlowStudentRuntime"
    && new URLSearchParams(window.location.search).get("preview") === "1" ? "teacher" : authRole;
  const authReady = authReadyRole === authSessionRole;
  const authRestore = useRef<AbortController | null>(null);
  const [teacherIdentity, setTeacherIdentity] = useState<AuthIdentity | null>(null);
  const [studentIdentity, setStudentIdentity] = useState<AuthIdentity | null>(null);
  const isProfilePage = window.location.pathname === "/profile";
  const isUnifiedWorkspace = window.location.pathname === "/workspace";
  const isAdminPage = Boolean(ADMIN_SECTIONS[screen]);
  const legacySessionRole = isUnifiedWorkspace || isProfilePage || isAdminPage || screen === "adminModels" ? null : authSessionRole;
  const [accountSession, setAccountSession] = useState<AccountSession | null>(null);
  const [workspaceError, setWorkspaceError] = useState("");
  const [driveSession, setDriveSession] = useState<{ generation: string; enabled: boolean; error: string } | null>(null);
  const [routeSearch, setRouteSearch] = useState(window.location.search);
  const flowView: FlowView = new URLSearchParams(routeSearch).get("view") === "created" ? "created" : "received";
  const directFlowAttempt = useRef<{ key: string; request: Promise<RuntimeFlowInstance> } | null>(null);
  const [directFlowError, setDirectFlowError] = useState<{ flowId: string; message: string } | null>(null);
  const [cloudRefresh, setCloudRefresh] = useState(0);
  useStudentPresence((isUnifiedWorkspace ? !!accountSession : authReady) && authRole === "student" ? studentIdentity?.id ?? null : null);
  const [tab, setTab] = useState<Tab>("edit");
  const [students, setStudents] = useState<Student[]>(initialStudents);
  const [accounts, setAccounts] = useState<StudentAccount[]>(initialAccounts);
  const [activeUser, setActiveUser] = useState<StudentAccount | null>(null);
  const [academicProcesses, setAcademicProcesses] = useState<AcademicProcess[]>([]);
  const [workflowGroups, setWorkflowGroups] = useState<WorkflowGroup[]>([]);
  const [loadedFlowActorKey, setLoadedFlowActorKey] = useState<string | null>(null);
  const [academicFlowsLoadError, setAcademicFlowsLoadError] = useState("");
  const [activeAcademicProcessId, setActiveAcademicProcessId] = useState<string | null>(
    initialRoute.processId,
  );
  const [teacherInvitationToken, setTeacherInvitationToken] = useState<string | null>(
    initialRoute.teacherInvitationToken,
  );
  const [activeRuntimeInstanceId, setActiveRuntimeInstanceId] = useState<string | null>(
    initialRoute.studentInstanceId,
  );
  const [runtimeInstance, setRuntimeInstance] = useState<RuntimeFlowInstance | null>(null);
  const [collectionTitle, setCollectionTitle] = useState("密码学作业提交");
  const [fileNamePattern, setFileNamePattern] = useState("学号-姓名-材料名称.docx");
  const [deadline, setDeadline] = useState("2026-07-20 23:59");
  const [draftStudent, setDraftStudent] = useState<DraftStudent>({
    name: "",
    studentNo: "",
    className: "",
  });
  const [submitter, setSubmitter] = useState({ name: "李四", studentNo: "20240002" });
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [notice, setNotice] = useState("最近保存 12:28");

  const applyRoute = useCallback((route: AppRoute) => {
    setRouteSearch(window.location.search);
    setActiveAcademicProcessId(route.processId);
    setActiveRuntimeInstanceId(route.studentInstanceId);
    setTeacherInvitationToken(route.teacherInvitationToken);
    if (window.location.pathname !== "/workspace") setAuthRole(route.authRole);
    setScreen(route.screen);
  }, []);

  useEffect(() => {
    const syncRoute = () => {
      applyRoute(getRouteFromPathname());
    };

    window.addEventListener("popstate", syncRoute);
    return () => window.removeEventListener("popstate", syncRoute);
  }, [applyRoute]);

  useEffect(() => {
    if (!authReady) return;
    const currentRoute = getRouteFromPathname();
    const inUnifiedWorkspace = window.location.pathname === "/workspace";
    if (!inUnifiedWorkspace && !ADMIN_SECTIONS[currentRoute.screen] && currentRoute.screen !== "profile" && TEACHER_AUTHENTICATED_SCREENS.includes(currentRoute.screen) && !teacherIdentity) {
      window.history.replaceState(null, "", signInPath("teacher"));
      applyRoute(getRouteFromPathname());
      return;
    }
    const isRuntimePreview = currentRoute.screen === "academicFlowStudentRuntime"
      && new URLSearchParams(window.location.search).get("preview") === "1";
    if (
      !inUnifiedWorkspace
      && STUDENT_AUTHENTICATED_SCREENS.includes(currentRoute.screen)
      && !isRuntimePreview
      && !studentIdentity
    ) {
      window.history.replaceState(null, "", signInPath("student"));
      applyRoute(getRouteFromPathname());
    }
  }, [applyRoute, authReady, screen, studentIdentity, teacherIdentity]);

  useEffect(() => {
    if (!authReady || !studentIdentity || window.location.pathname === "/workspace") return;
    const isRuntimePreview = screen === "academicFlowStudentRuntime"
      && new URLSearchParams(window.location.search).get("preview") === "1";
    if (isRuntimePreview || !STUDENT_AUTHENTICATED_SCREENS.includes(screen)) return;
    if (studentIdentity.mustChangePassword && screen !== "studentChangePassword") {
      pushAppPath("/student/change-password");
      setScreen("studentChangePassword");
      return;
    }
    if (!studentIdentity.mustChangePassword && screen === "studentChangePassword") {
      pushAppPath("/workspace?section=flows");
      setScreen("studentHome");
    }
  }, [authReady, screen, studentIdentity]);

  const workspaceRestricted = isUnifiedWorkspace && Boolean(accountSession?.restrictedActions.length);
  const directFlowId = isUnifiedWorkspace
    ? new URLSearchParams(routeSearch).get("openFlow") : null;
  useEffect(() => {
    if (!isUnifiedWorkspace || !accountSession || workspaceRestricted || !directFlowId
        || !/^[A-Za-z0-9_-]{1,128}$/.test(directFlowId)) return;
    const requestKey = `${accountSession.userId ?? `${accountSession.accountType}:${accountSession.id}`}:${accountSession.userGeneration ?? "legacy"}:${directFlowId}`;
    let request = directFlowAttempt.current?.key === requestKey
      ? directFlowAttempt.current.request : null;
    if (!request) {
      request = workflowApi.enterFlow(directFlowId);
      directFlowAttempt.current = { key: requestKey, request };
    }
    setDirectFlowError(null);
    let active = true;
    void request.then(instance => {
      if (!active) return;
      if (directFlowAttempt.current?.key === requestKey) directFlowAttempt.current = null;
      setRuntimeInstance(instance);
      pushAppPath(`/workspace?section=flows&view=received&instanceId=${encodeURIComponent(instance.id)}`);
      applyRoute(getRouteFromPathname());
    }).catch(() => {
      if (!active) return;
      if (directFlowAttempt.current?.key === requestKey) directFlowAttempt.current = null;
      setDirectFlowError({
        flowId: directFlowId,
        message: "这项任务已撤回，或当前账号没有有效办理权限。",
      });
    });
    return () => { active = false; };
  }, [accountSession, applyRoute, directFlowId, isUnifiedWorkspace, workspaceRestricted]);
  const flowActor = isUnifiedWorkspace ? accountSession : teacherIdentity;
  const flowActorKey = flowActor && !workspaceRestricted && (isUnifiedWorkspace || !flowActor.mustChangePassword)
    ? (isUnifiedWorkspace && accountSession
      ? `${accountSession.userId ?? `${accountSession.accountType}:${accountSession.id}`}:${accountSession.userGeneration ?? "legacy"}`
      : `teacher:${flowActor.id}`)
    : null;
  const academicFlowsLoaded = flowActorKey !== null && loadedFlowActorKey === flowActorKey;

  useEffect(() => {
    if (!flowActorKey) {
      setAcademicProcesses([]);
      setWorkflowGroups([]);
      setLoadedFlowActorKey(null);
      setAcademicFlowsLoadError("");
      return;
    }
    let cancelled = false;
    setAcademicProcesses([]);
    setWorkflowGroups([]);
    setLoadedFlowActorKey(null);
    setAcademicFlowsLoadError("");
    Promise.all([workflowApi.listFlows(), workflowApi.listWorkflowGroups()])
      .then(([flows, groups]) => {
        if (!cancelled) {
          setAcademicProcesses(flows.map(mapServerFlow));
          setWorkflowGroups(groups);
        }
      })
      .catch((reason: Error) => {
        if (!cancelled) setAcademicFlowsLoadError(reason.message || "流程加载失败");
      })
      .finally(() => {
        if (!cancelled) setLoadedFlowActorKey(flowActorKey);
      });
    return () => {
      cancelled = true;
    };
  }, [flowActorKey]);

  useEffect(() => {
    const abort = new AbortController();
    authRestore.current = abort;
    if (legacySessionRole === null) {
      setWorkspaceError("");
      void authApi.currentAccount(abort.signal).then(account => {
        if (abort.signal.aborted) return;
        setAuthRole(account.accountType);
        setTeacherIdentity(account.accountType === "teacher" ? account : null);
        setStudentIdentity(account.accountType === "student" ? account : null);
        setAccountSession(account);
        setAuthReadyRole(account.accountType);
      }).catch(error => {
        if (abort.signal.aborted) return;
        setAccountSession(null);
        setTeacherIdentity(null);
        setStudentIdentity(null);
        if (error instanceof AuthApiError && (error.status === 401 || error.status === 409)) {
          window.history.replaceState(null, "", isProfilePage ? "/login" : signInPath("student"));
          applyRoute(getRouteFromPathname());
        } else {
          setWorkspaceError(error instanceof Error ? error.message : "工作台暂不可用");
        }
      });
    } else {
      void authApi.me(legacySessionRole, abort.signal).then(identity => {
        if (abort.signal.aborted) return;
        if (legacySessionRole === "teacher") setTeacherIdentity(identity);
        else setStudentIdentity(identity);
      }).catch(() => {
        if (abort.signal.aborted) return;
        if (legacySessionRole === "teacher") setTeacherIdentity(null);
        else setStudentIdentity(null);
      }).finally(() => {
        if (!abort.signal.aborted) setAuthReadyRole(legacySessionRole);
      });
    }
    return () => { abort.abort(); if (authRestore.current === abort) authRestore.current = null; };
  }, [applyRoute, isProfilePage, legacySessionRole]);

  const workspaceUserGeneration = isUnifiedWorkspace && !workspaceRestricted
    && accountSession?.userId && accountSession.userGeneration
    ? `${accountSession.userId}:${accountSession.userGeneration}` : undefined;
  const currentDriveSession = driveSession?.generation === workspaceUserGeneration ? driveSession : null;
  useEffect(() => {
    let active = true;
    taskApi.pinUser(null);
    setDriveSession(null);
    if (!workspaceUserGeneration) return;
    void Promise.all([taskApi.currentUser(), taskApi.availability()]).then(([user, availability]) => {
      if (!active) return;
      if (`${user.userId}:${user.userGeneration}` !== workspaceUserGeneration) throw new Error("当前账号已切换，请重新打开工作台");
      taskApi.pinUser(user);
      setDriveSession({ generation: workspaceUserGeneration, enabled: Boolean(availability.driveEnabled), error: "" });
    }).catch(error => {
      if (active) setDriveSession({ generation: workspaceUserGeneration, enabled: false,
        error: error instanceof Error ? error.message : "OSS 云盘暂不可用" });
    });
    return () => { active = false; };
  }, [workspaceUserGeneration]);

  const stats = useMemo(() => {
    const submitted = students.filter((student) => student.submitStatus !== "未提交").length;
    const overwritten = students.filter((student) => student.submitStatus === "已覆盖").length;
    const temporary = students.filter((student) => student.source === "临时添加").length;
    const failed = students.filter((student) => student.checkStatus === "检查失败").length;
    return {
      total: students.length,
      submitted,
      overwritten,
      temporary,
      unsubmitted: students.length - submitted,
      failed,
    };
  }, [students]);

  const openWorkspace = (nextTab: Tab, user: StudentAccount | null = activeUser) => {
    setActiveUser(user);
    if (user) {
      setSubmitter({ name: user.name, studentNo: user.studentNo });
    }
    setTab(nextTab);
    setScreen("workspace");
  };

  const openHome = () => navigateWorkspace("oss");

  const navigateAuth = (mode: "forgot" | "login" | "register", role: AuthRole) => {
    const pathname = role === "teacher"
      ? mode === "forgot" ? "/teacher/forgot-password" : "/login?role=teacher"
      : mode === "forgot" ? "/student/forgot-password"
        : mode === "register" ? "/student/register" : "/login";
    pushAppPath(pathname);
    applyRoute(getRouteFromPathname());
  };

  const completeAuthentication = (role: AuthRole, identity: AuthIdentity | AccountSession) => {
    const destination = loginDestination(new URLSearchParams(window.location.search).get("next"), role);
    authRestore.current?.abort();
    setAuthRole(role);
    setAuthReadyRole(role);
    setAccountSession("accountType" in identity ? identity : null);
    setTeacherIdentity(role === "teacher" ? identity : null);
    setStudentIdentity(role === "student" ? identity : null);
    const target = destination
      ?? (screen === "adminModels" ? "/admin/models" : null)
      ?? ("systemRole" in identity && identity.systemRole === "system_admin" ? "/admin/users" : null)
      ?? (role === "teacher" ? "/workspace?section=flows&view=created" : "/workspace?section=flows");
    pushAppPath(target);
    applyRoute(getRouteFromPathname());
  };

  const logoutRole = async (role: AuthRole) => {
    await authApi.logout();
    authRestore.current?.abort();
    taskApi.pinUser(null);
    setAccountSession(null);
    setTeacherIdentity(null);
    setStudentIdentity(null);
    navigateAuth("login", role);
  };

  const completePasswordChange = (role: AuthRole) => {
    setAccountSession(null);
    if (role === "teacher") setTeacherIdentity(null);
    else setStudentIdentity(null);
    navigateAuth("login", role);
  };

  const openWorkflowTemplates = (sourceId?: string) => {
    pushAppPath(`/workspace?section=templates${sourceId ? `&source=${encodeURIComponent(sourceId)}` : ""}`);
    applyRoute(getRouteFromPathname());
  };

  const navigateFlowView = (view: FlowView) => {
    pushAppPath(`/workspace?section=flows&view=${view}`);
    applyRoute(getRouteFromPathname());
  };

  const openCreateFlow = () => {
    pushAppPath("/workspace?section=flows&view=created&create=1");
    applyRoute(getRouteFromPathname());
  };

  const openAcademicFlow = () => {
    navigateFlowView("created");
  };

  const openProfile = () => {
    if (accountSession) setAuthRole(accountSession.accountType);
    pushAppPath("/profile");
    setScreen("profile");
  };

  const openAcademicProcess = (processId: string) => {
    pushAppPath(`/workspace?section=flows&view=created&flowId=${encodeURIComponent(processId)}`);
    applyRoute(getRouteFromPathname());
  };

  const navigateWorkspace = (section: WorkspaceSection) => {
    if (section === "flows") {
      const current = new URLSearchParams(window.location.search);
      const view = current.get("section") === "flows" && current.get("view") === "created" ? "created" : "received";
      pushAppPath(`/workspace?section=flows&view=${view}`);
    } else {
      pushAppPath("/workspace?section=" + section);
    }
    applyRoute(getRouteFromPathname());
  };

  const publishAcademicProcess = async (
    process: AcademicProcess,
    expectedDraftConfigHash?: string | null,
    expectedCurrentVersionId?: string | null,
  ) => {
    const serverId = process.serverId ?? (await workflowApi.createFlow(process)).id;
    const saved = { ...process, id: serverId, serverId };
    const published = await workflowApi.publish(
      serverId,
      saved,
      expectedDraftConfigHash,
      expectedCurrentVersionId,
    );
    return {
      ...saved,
      draftConfig: { nodes: saved.nodes, edges: saved.edges },
      hasUnpublishedChanges: false,
      published: true,
      publishedNodeIds: saved.nodes.map((node) => node.id),
      publishedVersionId: published.flowVersionId,
      publishedVersionNo: published.versionNo,
    };
  };

  const saveAcademicProcess = async (process: AcademicProcess) => {
    const serverId = process.serverId ?? process.id;
    return mapServerFlow(await workflowApi.saveDraft(serverId, process));
  };

  const updateAcademicProcess = (nextProcess: AcademicProcess) => {
    setAcademicProcesses((current) => {
      const exists = current.some((process) => process.id === nextProcess.id);
      if (!exists) {
        return [...current, nextProcess];
      }
      return current.map((process) => (process.id === nextProcess.id ? nextProcess : process));
    });
  };

  const addTemporaryStudent = () => {
    if (!draftStudent.name.trim() || !draftStudent.studentNo.trim()) {
      setNotice("请填写临时学生姓名和学号");
      return;
    }

    const exists = students.some((student) => student.studentNo === draftStudent.studentNo.trim());
    if (exists) {
      setNotice("该学号已在名单中");
      return;
    }

    const nextStudent: Student = {
      name: draftStudent.name.trim(),
      studentNo: draftStudent.studentNo.trim(),
      className: draftStudent.className.trim() || "临时",
      source: "临时添加",
      submitStatus: "未提交",
      checkStatus: "-",
      submitCount: 0,
    };

    setStudents((current) => [...current, nextStudent]);
    setAccounts((current) => [
      ...current,
      {
        name: nextStudent.name,
        studentNo: nextStudent.studentNo,
        password: `${nextStudent.studentNo.slice(-4)}Aa`,
      },
    ]);
    setDraftStudent({ name: "", studentNo: "", className: "" });
    setNotice("已临时添加学生");
  };

  const login = (name: string, studentNo: string, password: string) => {
    const account = accounts.find(
      (item) => item.name === name.trim() && item.studentNo === studentNo.trim(),
    );

    if (!account || account.password !== password) {
      setNotice("姓名、学号或密码不正确");
      return false;
    }

    setNotice(`${account.name} 已登录`);
    openWorkspace("fill", account);
    return true;
  };

  const resetPassword = (name: string, studentNo: string, password: string) => {
    const exists = accounts.some(
      (item) => item.name === name.trim() && item.studentNo === studentNo.trim(),
    );

    if (!exists) {
      setNotice("未找到匹配的学生账号");
      return false;
    }

    setAccounts((current) =>
      current.map((item) =>
        item.studentNo === studentNo.trim() ? { ...item, password } : item,
      ),
    );
    setNotice("密码已重置，请重新登录");
    setScreen("login");
    return true;
  };

  const changePassword = (
    name: string,
    studentNo: string,
    oldPassword: string,
    newPassword: string,
  ) => {
    const account = accounts.find(
      (item) => item.name === name.trim() && item.studentNo === studentNo.trim(),
    );

    if (!account || account.password !== oldPassword) {
      setNotice("原密码不正确");
      return false;
    }

    const nextAccount = { ...account, password: newPassword };
    setAccounts((current) =>
      current.map((item) => (item.studentNo === account.studentNo ? nextAccount : item)),
    );
    setActiveUser((current) =>
      current?.studentNo === account.studentNo ? nextAccount : current,
    );
    setNotice("密码已修改");
    openWorkspace("fill", nextAccount);
    return true;
  };

  const logout = () => {
    setActiveUser(null);
    setSelectedFile(null);
    openHome();
    setNotice("已退出登录");
  };

  const submitForm = () => {
    const matched = students.find(
      (student) => student.name === submitter.name && student.studentNo === submitter.studentNo,
    );

    if (!matched) {
      setNotice("姓名与学号不在学生名单中");
      return;
    }

    if (!selectedFile) {
      setNotice("请先上传 DOCX 材料");
      return;
    }

    const materialName = selectedFile.name.replace(/\.docx$/i, "") || "DOCX材料";
    const renamedFile = makeFileName(fileNamePattern, matched, materialName);

    setStudents((current) =>
      current.map((student) => {
        if (student.studentNo !== matched.studentNo) {
          return student;
        }

        const nextCount = student.submitCount + 1;
        return {
          ...student,
          submitStatus: nextCount > 1 ? "已覆盖" : "已提交",
          checkStatus: "检查中",
          fileName: renamedFile,
          submitCount: nextCount,
        };
      }),
    );
    setNotice(`已提交并自动命名：${renamedFile}`);
    setTab("stats");
  };

  const renderScreen = () => {
  if (isUnifiedWorkspace && accountSession && directFlowId && !workspaceRestricted) {
    if (!/^[A-Za-z0-9_-]{1,128}$/.test(directFlowId)) {
      return <main className="auth-loading-page" role="alert">
        <strong>任务链接无效</strong>
        <button type="button" onClick={() => navigateFlowView("received")}>查看我办理的任务</button>
      </main>;
    }
    if (directFlowError?.flowId === directFlowId) {
      return <main className="auth-loading-page" role="alert">
        <strong>暂时无法打开这项任务</strong>
        <p>{directFlowError.message}</p>
        <button type="button" onClick={() => navigateFlowView("received")}>查看我办理的任务</button>
      </main>;
    }
    return <main className="auth-loading-page" aria-live="polite"><strong>正在打开任务…</strong></main>;
  }
  if (screen === "authLogin") {
    // Avoid racing an initial session response with a new login.
    if (!authReady) return <main className="auth-loading-page"><strong>正在准备登录…</strong></main>;
    return <AuthPortal
      key={authRole}
      mode="login"
      notice={new URLSearchParams(window.location.search).get("notice") === "invitation-required"
        ? "教师账号需要通过超级管理员邀请链接注册" : ""}
      onAuthenticated={completeAuthentication}
      onNavigate={navigateAuth}
      role={authRole}
    />;
  }

  if (screen === "authRegister") {
    return <AuthPortal
      key={`${screen}-${authRole}`}
      mode="register"
      onAuthenticated={completeAuthentication}
      onNavigate={navigateAuth}
      role={authRole}
    />;
  }

  if (screen === "teacherInvitation" && teacherInvitationToken) {
    return (
      <TeacherInvitationRegistrationPage
        onAccepted={(identity) => completeAuthentication("teacher", identity)}
        onTeacherLogin={() => navigateAuth("login", "teacher")}
        token={teacherInvitationToken}
      />
    );
  }

  if (screen === "authForgot") {
    return (
      <SmsPasswordRecovery
        role={authRole}
        onBack={() => navigateAuth("login", authRole)}
      />
    );
  }

  const isRuntimePreview = screen === "academicFlowStudentRuntime"
    && new URLSearchParams(window.location.search).get("preview") === "1";
  const requiresStudentIdentity = screen !== "profile" && (isUnifiedWorkspace ? accountSession?.accountType === "student"
    : STUDENT_AUTHENTICATED_SCREENS.includes(screen) && !isRuntimePreview);
  const requiresTeacherIdentity = screen !== "profile" && !ADMIN_SECTIONS[screen] && (isUnifiedWorkspace ? accountSession?.accountType === "teacher"
    : TEACHER_AUTHENTICATED_SCREENS.includes(screen));
  if (!isUnifiedWorkspace && !authReady && (requiresTeacherIdentity || requiresStudentIdentity)) {
    return (
      <main className="auth-loading-page">
        <strong>正在验证登录状态</strong>
      </main>
    );
  }

  if (requiresTeacherIdentity && !teacherIdentity) {
    return (
      <AuthPortal
        mode="login"
        onAuthenticated={completeAuthentication}
        onNavigate={navigateAuth}
        role="teacher"
      />
    );
  }

  if (requiresTeacherIdentity && teacherIdentity?.mustChangePassword) {
    return <main className="role-auth-page"><StudentPasswordChangeForm identity={teacherIdentity} onChanged={setTeacherIdentity} onLogout={() => logoutRole("teacher")} /></main>;
  }

  if (requiresStudentIdentity && !studentIdentity) {
    return (
      <AuthPortal
        mode="login"
        onAuthenticated={completeAuthentication}
        onNavigate={navigateAuth}
        role="student"
      />
    );
  }

  if (
    requiresStudentIdentity
    && studentIdentity?.mustChangePassword
  ) {
    return (
      <main className="role-auth-page">
        <section className="role-auth-brand">
          <span className="oa-brand-mark">OA</span>
          <p>学生账户安全</p>
          <h1>首次登录请修改密码</h1>
          <div>完成改密后即可继续访问原有流程，已填写内容不会删除。</div>
        </section>
        <section className="role-auth-main">
          <StudentPasswordChangeForm
            identity={studentIdentity}
            onChanged={(identity) => {
              setStudentIdentity(identity);
              if (!isUnifiedWorkspace) navigateWorkspace("flows");
            }}
            onLogout={() => logoutRole("student")}
          />
        </section>
      </main>
    );
  }

  if (requiresStudentIdentity && studentIdentity && !studentIdentity.phoneBound) {
    return <RequiredPhoneBinding key={studentIdentity.id} onBound={setStudentIdentity} />;
  }

  if (screen === "studentChangePassword") {
    return <main className="auth-loading-page"><strong>正在进入学生中心</strong></main>;
  }

  if (screen === "profile") {
    const profileIdentity = accountSession ?? teacherIdentity ?? studentIdentity;
    const profileRole: AuthRole = accountSession?.accountType ?? (teacherIdentity ? "teacher" : "student");
    if (!profileIdentity) return <main className="auth-loading-page"><strong>{workspaceError || "正在恢复账户中心…"}</strong></main>;
    if (accountSession?.restrictedActions.includes("change_password_required")) {
      return <main className="role-auth-page"><StudentPasswordChangeForm identity={profileIdentity} onChanged={() => completePasswordChange(profileRole)} onLogout={() => logoutRole(profileRole)} /></main>;
    }
    if (accountSession?.restrictedActions.includes("phone_binding_required")) {
      return <ProfilePage key={`${profileIdentity.userId ?? profileRole}:${profileIdentity.userGeneration ?? "legacy"}:${profileIdentity.id}`} identity={profileIdentity} accountType={profileRole}
        systemRole={accountSession.systemRole} canConfigureModels={Boolean(accountSession.userId && accountSession.userGeneration)}
        onBack={() => navigateFlowView("created")} onLogout={() => logoutRole(profileRole)}
        onPasswordChanged={() => completePasswordChange(profileRole)} />;
    }
    return <ProfilePage
      key={`${profileIdentity.userId ?? profileRole}:${profileIdentity.userGeneration ?? "legacy"}:${profileIdentity.id}`}
      identity={profileIdentity}
      accountType={profileRole}
      systemRole={accountSession?.systemRole ?? "user"}
      canConfigureModels={Boolean(accountSession?.userId && accountSession.userGeneration)}
      onBack={() => navigateFlowView(profileRole === "student" ? "received" : "created")}
      onLogout={() => logoutRole(profileRole)}
      onPasswordChanged={() => completePasswordChange(profileRole)}
    />;
  }

  if (screen === "adminModels") {
    const modelIdentity = accountSession ?? teacherIdentity;
    if (!modelIdentity) {
      if (!authReady) return <main className="auth-loading-page"><strong>正在核验用户身份…</strong></main>;
      return <AuthPortal mode="login" onAuthenticated={completeAuthentication} onNavigate={navigateAuth} role="student" />;
    }
    return <ModelCardsAdminPage key={`${modelIdentity.userId ?? "legacy"}:${modelIdentity.userGeneration ?? "legacy"}:${modelIdentity.id}`} identity={modelIdentity}
      authorized={Boolean(modelIdentity.userId && modelIdentity.userGeneration)} onBack={openAcademicFlow} />;
  }

  const adminSection = ADMIN_SECTIONS[screen];
  if (adminSection) {
    if (!accountSession) {
      if (!authReady) return <main className="auth-loading-page"><strong>正在核验管理员身份…</strong></main>;
      return <AuthPortal mode="login" onAuthenticated={completeAuthentication} onNavigate={navigateAuth} role="student" />;
    }
    return <SystemAdminCenter key={`${accountSession.userId}:${accountSession.userGeneration}`} identity={accountSession} section={adminSection}
      onBack={() => navigateFlowView("created")}
      onLogout={() => logoutRole(accountSession.accountType)} />;
  }

  if (screen === "studentHome") {
    const section = new URLSearchParams(routeSearch).get("section") === "memory" ? "memory" : "flows";
    const receiverIdentity = accountSession ?? studentIdentity;
    if (!receiverIdentity) {
      return (
        <AuthPortal
          mode="login"
          onAuthenticated={completeAuthentication}
          onNavigate={navigateAuth}
          role="student"
        />
      );
    }
    return (
      <StudentAccountPage
        key={flowActorKey}
        identity={receiverIdentity}
        section={section}
        onOpenFlow={async (flowId) => {
          const instance = await workflowApi.enterFlow(flowId);
          setRuntimeInstance(instance);
          setActiveRuntimeInstanceId(instance.id);
          pushAppPath(`/workspace?section=flows&view=received&instanceId=${encodeURIComponent(instance.id)}`);
          setScreen("academicFlowStudentRuntime");
        }}
      />
    );
  }

  if (screen === "home") {
    if (currentDriveSession?.error) return <WorkspaceSectionUnavailable title="OSS 云盘" message={currentDriveSession.error} />;
    return <OssMaterialLibraryView key={`${flowActorKey}:${cloudRefresh}`} unifiedDrive={Boolean(currentDriveSession?.enabled)} />;
  }

  if (screen === "workflowTemplates") {
    if (!academicFlowsLoaded) return <main className="auth-loading-page"><strong>正在读取流程…</strong></main>;
    return <WorkflowTemplatesPage
      processes={academicProcesses}
      sourceFlowId={new URLSearchParams(window.location.search).get("source")}
      canPublish={Boolean(accountSession?.capabilities.includes("account.manage"))}
      onCreated={accountSession ? flow => {
        const process = mapServerFlow(flow);
        setAcademicProcesses((current) => [process, ...current]);
        openAcademicProcess(process.id);
      } : undefined}
    />;
  }

  if (screen === "academicFlow") {
    if (!accountSession) return <WorkspaceSectionUnavailable title="我创建的" />;
    if (!academicFlowsLoaded) return <main className="auth-loading-page"><strong>正在读取流程…</strong></main>;
    if (academicFlowsLoadError) return <WorkspaceSectionUnavailable title="我创建的" message={academicFlowsLoadError} />;
    return (
      <AcademicFlowView
        onImportedProcess={(flow) => {
          const imported = mapServerFlow(flow);
          setAcademicProcesses((current) => [imported, ...current.filter((item) => item.id !== imported.id)]);
          openAcademicProcess(imported.id);
        }}
        key={`${flowActorKey}:${new URLSearchParams(routeSearch).get("create") ?? "created"}`}
        initiallyCreate={new URLSearchParams(routeSearch).get("create") === "1"}
        processes={academicProcesses}
        workflowGroups={workflowGroups}
        onDeleteProcess={async (process) => {
          await workflowApi.remove(process.serverId ?? process.id);
          setAcademicProcesses((current) => current.filter((item) => item.id !== process.id));
        }}
        onCreateProcess={async (name, groupId) => {
          const draft = { ...createAcademicProcess(name), groupId };
          const created = await workflowApi.createFlow(draft);
          const process = mapServerFlow(created);
          setAcademicProcesses((current) => [process, ...current]);
          return process;
        }}
        onCreateGroup={async (name) => {
          const group = await workflowApi.createWorkflowGroup(name);
          setWorkflowGroups((current) => [...current, group]);
          return group;
        }}
        onRenameGroup={async (groupId, name) => {
          const group = await workflowApi.renameWorkflowGroup(groupId, name);
          setWorkflowGroups((current) =>
            current.map((item) => (item.id === groupId ? group : item)),
          );
        }}
        onDeleteGroup={async (groupId) => {
          await workflowApi.deleteWorkflowGroup(groupId);
          setWorkflowGroups((current) => current.filter((group) => group.id !== groupId));
        }}
        onMoveProcess={async (processId, groupId) => {
          const process = academicProcesses.find((item) => item.id === processId);
          if (!process || process.groupId === groupId) return;
          const previousGroupId = process.groupId;
          setAcademicProcesses((current) => current.map((item) =>
            item.id === processId ? { ...item, groupId } : item
          ));
          try {
            const moved = mapServerFlow(
              await workflowApi.moveFlowToGroup(process.serverId ?? process.id, groupId),
            );
            setAcademicProcesses((current) => current.map((item) =>
              item.id === processId ? moved : item
            ));
          } catch (error) {
            setAcademicProcesses((current) => current.map((item) =>
              item.id === processId ? { ...item, groupId: previousGroupId } : item
            ));
            if (error instanceof ApiError && error.status === 404) {
              const [flows, groups] = await Promise.all([
                workflowApi.listFlows(),
                workflowApi.listWorkflowGroups(),
              ]);
              setAcademicProcesses(flows.map(mapServerFlow));
              setWorkflowGroups(groups);
            }
            throw error;
          }
        }}
        onCloneProcess={async (source, name) => {
          const cloned = mapServerFlow(
            await workflowApi.cloneFlow(source.serverId ?? source.id, name),
          );
          setAcademicProcesses((current) => [
            cloned,
            ...current.filter((process) => process.id !== cloned.id),
          ]);
          return cloned;
        }}
        onRenameProcess={async (process, name) => {
          const renamed = mapServerFlow(
            await workflowApi.renameFlow(process.serverId ?? process.id, name),
          );
          setAcademicProcesses((current) =>
            current.map((item) => (item.id === renamed.id ? renamed : item)),
          );
          return renamed;
        }}
        onOpenProcess={openAcademicProcess}
        account={accountSession}
      />
    );
  }

  if (screen === "academicFlowDetail") {
    if (!accountSession) return <WorkspaceSectionUnavailable title="我创建的" />;
    const activeProcess =
      academicProcesses.find((process) => process.id === activeAcademicProcessId) ?? null;

    if (!academicFlowsLoaded) {
      return <main className="auth-loading-page"><strong>正在加载流程</strong></main>;
    }

    if (!activeProcess) {
      return (
        <main className="auth-loading-page">
          <strong>{academicFlowsLoadError || "流程不存在或无权访问"}</strong>
        </main>
      );
    }

    return (
      <AcademicFlowDesigner
        key={`${flowActorKey}:${activeProcess.id}`}
        process={activeProcess}
        onBack={openAcademicFlow}
        onPublishProcess={publishAcademicProcess}
        onProcessChange={updateAcademicProcess}
        onSaveProcess={saveAcademicProcess}
      />
    );
  }

  if (screen === "academicFlowStudentRuntime" && activeRuntimeInstanceId) {
    return (
      <StudentRuntimePage
        key={activeRuntimeInstanceId}
        initialInstance={runtimeInstance}
        instanceId={activeRuntimeInstanceId}
        sequenceEnabled={Boolean(accountSession?.userId && accountSession?.userGeneration)}
        preview={new URLSearchParams(window.location.search).get("preview") === "1"}
        onHome={() => {
          navigateFlowView(isRuntimePreview ? "created" : "received");
        }}
      />
    );
  }

  if (screen === "login") {
    return (
      <LoginView
        notice={notice}
        onBack={openHome}
        onChangePassword={() => setScreen("changePassword")}
        onLogin={login}
        onReset={() => setScreen("reset")}
      />
    );
  }

  if (screen === "reset") {
    return (
      <PasswordResetView
        notice={notice}
        onBack={() => setScreen("login")}
        onResetPassword={resetPassword}
      />
    );
  }

  if (screen === "changePassword") {
    return (
      <PasswordChangeView
        activeUser={activeUser}
        notice={notice}
        onBack={() => setScreen(activeUser ? "workspace" : "login")}
        onChangePassword={changePassword}
      />
    );
  }

  return (
    <div className="workspace">
      <TopBar
        activeUser={activeUser}
        collectionTitle={collectionTitle}
        notice={notice}
        onChangePassword={() => setScreen("changePassword")}
        onHome={openHome}
        onLogout={logout}
      />
      <nav className="tabs" aria-label="工作区">
        <button className={tab === "edit" ? "active" : ""} onClick={() => setTab("edit")}>
          编辑
        </button>
        <button className={tab === "stats" ? "active" : ""} onClick={() => setTab("stats")}>
          统计
        </button>
        <button className={tab === "settings" ? "active" : ""} onClick={() => setTab("settings")}>
          设置
        </button>
        <button className={tab === "fill" ? "active" : ""} onClick={() => setTab("fill")}>
          学生预览
        </button>
      </nav>

      {tab === "edit" && (
        <EditView collectionTitle={collectionTitle} onCollectionTitleChange={setCollectionTitle} />
      )}
      {tab === "stats" && <StatsView stats={stats} students={students} />}
      {tab === "settings" && (
        <SettingsView
          deadline={deadline}
          draftStudent={draftStudent}
          fileNamePattern={fileNamePattern}
          onAddStudent={addTemporaryStudent}
          onDeadlineChange={setDeadline}
          onDraftStudentChange={setDraftStudent}
          onFileNamePatternChange={setFileNamePattern}
          students={students}
        />
      )}
      {tab === "fill" && (
        <FillView
          activeUser={activeUser}
          fileNamePattern={fileNamePattern}
          onFileChange={setSelectedFile}
          onSubmit={submitForm}
          selectedFile={selectedFile}
          submitter={submitter}
          onSubmitterChange={setSubmitter}
        />
      )}
    </div>
  );
  };
  const assistantStudent = isUnifiedWorkspace ? accountSession?.accountType === "student" : STUDENT_AUTHENTICATED_SCREENS.includes(screen);
  const assistantPreview = screen === "academicFlowStudentRuntime"
    && new URLSearchParams(window.location.search).get("preview") === "1";
  const assistantIdentity = assistantStudent ? studentIdentity : teacherIdentity;
  const blockedWorkspace = workspaceRestricted;
  const content = isUnifiedWorkspace && !accountSession ? null : renderScreen();
  const activeWorkspaceSection = ((): WorkspaceSection => {
    const section = new URLSearchParams(window.location.search).get("section");
    return section === "memory" || section === "templates" || section === "oss" ? section : "flows";
  })();
  return (
    <ExportTasksProvider
      key={`${assistantStudent ? "student" : "teacher"}:${isUnifiedWorkspace ? (accountSession?.userId ?? accountSession?.id ?? "anonymous") : (assistantIdentity?.id ?? "anonymous")}:${isUnifiedWorkspace ? (accountSession?.userGeneration ?? "legacy") : "legacy"}:${assistantPreview}`}
      publisherKey={isUnifiedWorkspace ? flowActorKey : teacherIdentity?.id ?? null}
      audience={assistantStudent ? "student" : "teacher"}
      pageKey={`${screen}:${activeAcademicProcessId ?? ""}:${activeRuntimeInstanceId ?? ""}`}
      currentFlowId={screen === "academicFlowDetail" ? activeAcademicProcessId : null}
      currentInstanceId={screen === "academicFlowStudentRuntime" ? activeRuntimeInstanceId : null}
      onOpenTeacherFlow={openAcademicProcess}
      onOpenStudentFlow={async (flowId) => {
        const instance = await workflowApi.enterFlow(flowId);
        setRuntimeInstance(instance);
        setActiveRuntimeInstanceId(instance.id);
        pushAppPath(`/workspace?section=flows&view=received&instanceId=${encodeURIComponent(instance.id)}`);
        setScreen("academicFlowStudentRuntime");
      }}
      visible={(isUnifiedWorkspace ? !!accountSession && !blockedWorkspace : authReady) && !assistantPreview && !!assistantIdentity
        && !assistantIdentity.mustChangePassword
        && (assistantStudent || TEACHER_AUTHENTICATED_SCREENS.includes(screen))}>
      {isUnifiedWorkspace && !blockedWorkspace && screen !== "academicFlowDetail" && screen !== "academicFlowStudentRuntime"
        ? accountSession ? <UnifiedWorkspaceShell active={activeWorkspaceSection} flowView={flowView} account={accountSession}
            onNavigate={navigateWorkspace}
            onFlowViewChange={navigateFlowView}
            onLogout={() => void logoutRole(accountSession.accountType)}
            onPasswordChanged={() => completePasswordChange(accountSession.accountType)}
            onProfile={openProfile}
            onCreateFlow={openCreateFlow}
            unifiedDrive={Boolean(currentDriveSession?.enabled)}
            onCloudUploaded={() => setCloudRefresh(value => value + 1)}>
            {content}
          </UnifiedWorkspaceShell>
          : <main className="auth-loading-page"><strong>{workspaceError || "正在恢复统一工作台"}</strong></main>
        : content}
    </ExportTasksProvider>
  );
}

function WorkspaceSectionUnavailable({ title, message = "当前登录账号没有此模块的历史数据权限。" }: { title: string; message?: string }) {
  return <section className="drive-main">
    <header className="drive-topbar"><WorkspaceSidebarTrigger /></header>
    <section className="drive-panel" aria-label={title}>
      <div className="drive-breadcrumb"><strong>{title}</strong></div>
      <p>{message}</p>
    </section>
  </section>;
}
