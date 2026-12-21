import React from "react";
import ReactDOM from "react-dom/client";

import "./styles.css";
import "./features/home/workspaceSidebar.css";
import { App } from "./App";

const TaskWorkspace = React.lazy(() => import("./features/tasks/TaskWorkspace"));

ReactDOM.createRoot(document.getElementById("root") as HTMLElement).render(
  <React.StrictMode>
    {["/tasks", "/drive", "/memory"].includes(window.location.pathname.replace(/\/$/, "")) ? (
      <React.Suspense fallback={<main className="auth-loading-page">正在打开工作台…</main>}>
        <TaskWorkspace />
      </React.Suspense>
    ) : <App />}
  </React.StrictMode>,
);
