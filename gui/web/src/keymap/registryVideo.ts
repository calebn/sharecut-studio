import type { KeymapCommand } from "./registry";

const DIGITS = ["1", "2", "3", "4", "5", "6", "7", "8", "9"];

export const VIDEO_KEYMAP_COMMANDS: readonly KeymapCommand[] = [
  {
    id: "video.switchAngle",
    category: "video",
    label: "Switch to camera",
    keys: DIGITS,
    physical: true,
    displayKeys: "1–9",
    remappable: false,
    noRepeat: true,
    when: "programKeysActive",
    notes:
      "1–9 by key position, number pad too. Where that key types a shortcut on your layout (AZERTY -), hold Shift for the camera. Playing: from the playhead until the next key, a pause, a seek or Esc. Paused: from the playhead to the next cut. With a range selected: over the range. While reviewing or with a shot selected: that shot's angle",
  },
  {
    id: "video.previewAngle",
    category: "video",
    label: "Preview camera while held",
    keys: DIGITS,
    physical: true,
    displayKeys: "1–9",
    remappable: false,
    bareKey: false,
    requireAlt: true,
    release: true,
    when: "programPreviewActive",
    notes:
      "Alt+1–9. Chrome on Linux may keep Alt+1–8 for tab switching (desktop app unaffected)",
  },
  {
    id: "video.wide",
    category: "video",
    label: "Switch to the wide",
    keys: ["W"],
    requireShift: false,
    noRepeat: true,
    when: "programKeysActive",
    notes: "Same rules as 1–9",
  },
  {
    id: "video.grid",
    category: "video",
    label: "Switch to a grid",
    keys: ["G"],
    requireShift: false,
    noRepeat: true,
    when: "programKeysActive",
    notes: "G again cycles 2-up, 3-up, 4-up",
  },
  {
    id: "video.endLivePin",
    category: "video",
    label: "End live switch",
    keys: ["Escape"],
    when: "programLivePin",
    notes: "Keeps what was switched up to the playhead",
  },
  {
    id: "video.endReview",
    category: "video",
    label: "Done reviewing",
    keys: ["Escape"],
    when: "programReviewing",
    notes: "Stops stepping through the director's switches",
  },
  {
    id: "video.reviewPrev",
    category: "video",
    label: "Previous switch",
    keys: ["ArrowLeft"],
    requireShift: false,
    when: "programReviewing",
    notes: "Goes back one unreviewed switch and plays it",
  },
  {
    id: "video.reviewNext",
    category: "video",
    label: "Next switch",
    keys: ["ArrowRight"],
    requireShift: false,
    when: "programReviewing",
    notes:
      "Goes on to the next unreviewed switch and plays it. Does not mark it",
  },
  {
    id: "video.markReviewed",
    category: "video",
    label: "Mark reviewed",
    keys: ["Enter"],
    requireShift: false,
    noRepeat: true,
    when: "programReviewing",
    notes: "Keeps this switch and goes to the next",
  },
];

export const VIDEO_SHEET_SHORTCUTS: readonly string[] = [
  ...VIDEO_KEYMAP_COMMANDS.map((cmd) => cmd.id),
  "transport.togglePlay",
];
