import type { CommandDef } from "./types";

export const HISTORY_COMMANDS: Record<string, CommandDef> = {
  "edit.history": {
    id: "edit.history",
    category: "history",
    label: "Open history",
    keywords: ["undo", "redo", "steps", "restore", "past", "snapshot"],
    when: "canEditMix",
    notes:
      "Opens the History sheet, which stays reachable when Undo and Redo are both empty. Host or Editor.",
    breaksFollow: true,
  },
  "history.undo": {
    id: "history.undo",
    category: "history",
    label: "Undo",
    variants: ["Undo replacements", "Undo timing"],
    keywords: ["revert", "go back"],
    when: "canUndo",
    announcesGate: true,
  },
  "history.redo": {
    id: "history.redo",
    category: "history",
    label: "Redo",
    keywords: ["repeat"],
    when: "canRedo",
    announcesGate: true,
  },
  "history.preview": {
    id: "history.preview",
    category: "history",
    label: "View this point",
    variants: ["Go back to snapshot"],
    when: "hostProjectLoaded",
    notes:
      "Shows an earlier step or a snapshot in the banner without changing the project. Host only.",
    paletteRunnable: false,
  },
  "history.goBack": {
    id: "history.goBack",
    category: "history",
    label: "Go back to this",
    keywords: ["restore", "revert", "return"],
    when: "historyPreviewing",
    notes:
      "Makes the point you are viewing the project again, as one new step that Undo reverses. Host only.",
    announcesGate: true,
  },
  "history.returnToNow": {
    id: "history.returnToNow",
    category: "history",
    label: "Return to now",
    keywords: ["cancel", "back", "current"],
    when: "historyPreviewing",
    notes:
      "Stops viewing an earlier point; nothing changes. Esc when the History sheet is closed.",
  },
  "history.saveSnapshot": {
    id: "history.saveSnapshot",
    category: "history",
    label: "Save a snapshot…",
    variants: ["Save this point as a snapshot", "Save"],
    keywords: ["snapshot", "checkpoint", "bookmark"],
    when: "hostProjectLoaded",
    notes:
      "Names the current state (or the point you are viewing) so you can go back to it later. Adds no step. Host only.",
  },
};
