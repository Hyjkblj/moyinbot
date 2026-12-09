/** File type is also written in the filename; the icon is decorative. */
export function DocumentFormatIcon({ name }: { name: string }) {
  const pdf = /\.pdf$/i.test(name);
  return <svg className={`dw-format-icon ${pdf ? "is-pdf" : "is-word"}`} viewBox="0 0 28 32" aria-hidden="true">
    <path d="M4 1h13l7 7v23H4Z" fill="currentColor" fillOpacity=".08" stroke="currentColor" />
    <path d="M17 1v8h7" fill="none" stroke="currentColor" />
    <text x="14" y="23" textAnchor="middle" fill="currentColor" fontFamily="Arial,sans-serif" fontWeight="700" fontSize={pdf ? 9 : 14}>{pdf ? "PDF" : "W"}</text>
  </svg>;
}
