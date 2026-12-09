export function SidebarActionIcon({ kind }: { kind: "panel" | "close" | "plus" | "upload" }) {
  const path = kind === "panel" ? "M4 5h16M4 12h16M4 19h16" : kind === "close" ? "m5 5 14 14M19 5 5 19" : kind === "plus" ? "M12 5v14M5 12h14" : "M12 16V4m0 0L7 9m5-5 5 5M5 16v3h14v-3";
  return <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false"><path d={path} /></svg>;
}
