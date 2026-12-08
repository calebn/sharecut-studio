import type { KeymapCommand } from "./registry";

export const HISTORY_KEYMAP_COMMANDS: readonly KeymapCommand[] = [
  {
    id: "history.undo",
    category: "history",
    label: "Undo",
    keys: ["Z"],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    when: "canUndo",
    notes: "Mod+Z",
  },
  {
    id: "history.redo",
    category: "history",
    label: "Redo",
    keys: ["Z"],
    bareKey: false,
    requireMod: true,
    requireShift: true,
    when: "canRedo",
    notes: "Mod+Shift+Z",
  },
  {
    id: "history.returnToNow",
    category: "history",
    label: "Return to now",
    keys: ["Escape"],
    bareKey: true,
    when: "historyPreviewing",
    notes:
      "Esc while viewing an earlier point with the History sheet closed; an open sheet takes Esc first",
  },
];
