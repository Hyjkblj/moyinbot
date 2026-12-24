export type FlowView = "received" | "created";

const TABS: { id: FlowView; label: string }[] = [
  { id: "received", label: "我办理的" },
  { id: "created", label: "我创建的" },
];

export function FlowViewTabs({ value, onChange }: {
  value: FlowView;
  onChange: (view: FlowView) => void;
}) {
  return <div className="flow-view-tabs" role="group" aria-label="流程视图">
    {TABS.map(tab => <button
      key={tab.id}
      type="button"
      aria-pressed={value === tab.id}
      className={value === tab.id ? "is-active" : undefined}
      onClick={() => onChange(tab.id)}
    >
      {tab.label}
    </button>)}
  </div>;
}
