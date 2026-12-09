export function resolveSidebarItemState(activeKey: string, itemKey: string) {
  const active = activeKey === itemKey;
  return { active, ariaCurrent: active ? "page" as const : undefined };
}

export function getSidebarTabIndex(activeKey: string, itemKey: string) {
  return activeKey === itemKey ? 0 : -1;
}
