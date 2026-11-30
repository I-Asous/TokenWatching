export const VIEW_SHORTCUTS = {
  Digit1: { view: "home", label: "Alt+Shift+1" },
  Digit2: { view: "activity", label: "Alt+Shift+2" },
  Digit3: { view: "settings", label: "Alt+Shift+3" },
} as const;

export function viewForShortcut(event: KeyboardEvent) {
  if (!event.altKey || !event.shiftKey || event.ctrlKey || event.metaKey) return undefined;
  return VIEW_SHORTCUTS[event.code as keyof typeof VIEW_SHORTCUTS]?.view;
}

export function isEditing(target: EventTarget | null): boolean {
  const element = target as HTMLElement | null;
  return Boolean(element?.isContentEditable || element?.closest?.("input, textarea, select"));
}

export function hasOpenPopover(): boolean {
  return Boolean(document.querySelector("dialog[open], [popover]:popover-open"));
}
