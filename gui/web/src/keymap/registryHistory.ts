import type { KeyBinding } from "./registry";

export const HISTORY_KEY_BINDINGS: readonly KeyBinding[] = [
  {
    id: "history.undo",
    keys: ["Z"],
    bareKey: false,
    requireMod: true,
    requireShift: false,
    notes: "Mod+Z",
  },
  {
    id: "history.redo",
    keys: ["Z"],
    bareKey: false,
    requireMod: true,
    requireShift: true,
    notes: "Mod+Shift+Z",
  },
  {
    id: "history.returnToNow",
    keys: ["Escape"],
    bareKey: true,
    notes:
      "Esc while viewing an earlier point with the History sheet closed; an open sheet takes Esc first",
  },
];
