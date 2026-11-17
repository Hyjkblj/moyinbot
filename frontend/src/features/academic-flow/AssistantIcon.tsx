import type { CSSProperties } from "react";

type IconName = "assistant" | "bell" | "chat" | "companions" | "close" | "resize" | "refresh" | "flow" | "export" | "send" | "attach" | "clear";
const paths: Record<IconName, string> = {
  assistant: "M12 3v3M4 12H2m20 0h-2M8 16h8M8 11h.01M16 11h.01M7 6h10a3 3 0 0 1 3 3v9a3 3 0 0 1-3 3H7a3 3 0 0 1-3-3V9a3 3 0 0 1 3-3Z",
  bell: "M18 8a6 6 0 0 0-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9M10 21h4",
  chat: "M21 11.5a8.5 8.5 0 0 1-8.5 8.5H4l-2 2V11.5A8.5 8.5 0 0 1 10.5 3h2a8.5 8.5 0 0 1 8.5 8.5ZM7 9h9M7 14h6",
  companions: "M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2M9 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8ZM17 4a4 4 0 0 1 0 8m5 9v-2a4 4 0 0 0-3-3.87",
  close: "M6 6l12 12M6 18 18 6",
  resize: "M4 10V4h6M4 4l7 7m9 3v6h-6m6 0-7-7",
  refresh: "M20 7v5h-5M4 17v-5h5M6.1 6.1A8 8 0 0 1 20 12M4 12a8 8 0 0 0 13.9 5.9",
  flow: "M9 4H3v6h6V4Zm12 10h-6v6h6v-6ZM6 10v7h9M9 7h9v7",
  export: "M12 3v12m-4-4 4 4 4-4M4 15v5h16v-5",
  send: "m4 4 17 8-17 8 3-8-3-8Zm3 8h14",
  attach: "m9 13 6-6a3 3 0 0 1 4 4l-8 8a5 5 0 0 1-7-7l8-8",
  clear: "M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7m4-7v7",
};

export function AssistantIcon({ name, size = 18, style }: { name: IconName; size?: number; style?: CSSProperties }) {
  return <svg className="assistant-icon" viewBox="0 0 24 24" width={size} height={size} fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" style={style}><path d={paths[name]} /></svg>;
}
