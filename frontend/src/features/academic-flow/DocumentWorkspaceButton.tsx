import type { ButtonHTMLAttributes } from "react";

const paths = {
  back: "m14 6-6 6 6 6M8 12h12",
  upload: "M12 16V3m-5 5 5-5 5 5M4 15v5h16v-5",
  refresh: "M20 7v5h-5M4 17v-5h5M6 7a7 7 0 0 1 12-2l2 3M4 16l2 3a7 7 0 0 0 12-2",
  history: "M3 5v5h5M3 10a9 9 0 1 1 2 8m7-12v6l4 2",
  play: "m8 4 12 8-12 8Z",
  pause: "M8 5v14M16 5v14",
  stop: "M6 6h12v12H6Z",
  trash: "M3 6h18M9 6V3h6v3M6 6l1 15h10l1-15M10 10v7M14 10v7",
  close: "m6 6 12 12M6 18 18 6",
  search: "M16 16l5 5M18 10a8 8 0 1 1-16 0 8 8 0 0 1 16 0Z",
  check: "m5 12 4 4L19 6",
  code: "m8 6-6 6 6 6m8-12 6 6-6 6m-3-15-2 18",
  arrow: "M4 12h16m-6-6 6 6-6 6",
  flow: "M8 3h8v5H8ZM3 16h6v5H3Zm12 0h6v5h-6ZM12 8v4M6 16v-4h12v4",
  file: "M5 2h9l5 5v15H5ZM14 2v6h5M8 12h8m-8 4h6",
} satisfies Record<string, string>;

export function DocumentWorkspaceIcon({ name }: { name: keyof typeof paths }) {
  return <svg className="dw-control-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false"><path d={paths[name]} /></svg>;
}

type Props = ButtonHTMLAttributes<HTMLButtonElement> & { icon?: keyof typeof paths; pending?: boolean };

/** Native semantics and all call-site guards are preserved. Icons never carry the label. */
export function DocumentWorkspaceButton({ icon, pending = false, className = "", children, disabled, ...props }: Props) {
  return <button {...props} type={props.type ?? "button"} className={`dw-button ${className}`} disabled={disabled || pending} aria-busy={pending || undefined}>
    {icon ? <DocumentWorkspaceIcon name={icon} /> : null}<span className="dw-button-label">{children}</span>
  </button>;
}
