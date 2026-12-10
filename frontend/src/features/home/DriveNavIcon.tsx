export type DriveNavIconKind = "flow" | "template" | "cloud" | "tasks" | "learning" | "timeline" | "memory";

export function DriveNavIcon({ kind }: { kind: DriveNavIconKind }) {
  return <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false" style={{ flexShrink: 0 }}>
    {kind === "flow" ? <>
      <rect x="8" y="3" width="8" height="5" rx="1" />
      <path d="M12 8v4M5 16v-4h14v4" />
      <rect x="2" y="16" width="6" height="5" rx="1" />
      <rect x="16" y="16" width="6" height="5" rx="1" />
    </> : kind === "template" ? <>
      <rect x="7" y="7" width="13" height="14" rx="2" />
      <path d="M16 7V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v11a2 2 0 0 0 2 2h2M11 12h5M11 16h5" />
    </> : kind === "tasks" ? <>
      <rect x="4" y="3" width="16" height="18" rx="2" />
      <path d="m8 9 2 2 4-4M8 16h8" />
    </> : kind === "memory" ? <>
      <circle cx="6" cy="7" r="2.4" />
      <circle cx="18" cy="6" r="2.4" />
      <circle cx="12" cy="17" r="2.4" />
      <path d="M8 8.2 10.6 15M16 8.2 13.4 15M8.4 6.6h7.2" />
    </> : kind === "learning" ? <>
      <path d="M4 3v17h17M8 15l4-5 4 2 5-7" />
    </> : kind === "timeline" ? <>
      <circle cx="12" cy="12" r="9" />
      <path d="M12 7v5l3 2" />
    </> : <path d="M7 19a5 5 0 0 1-1-9.9 6.5 6.5 0 0 1 12.5-1.6A5.8 5.8 0 0 1 18 19Z" />}
  </svg>;
}
