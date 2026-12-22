import type { KeyBinding } from "./registry";

const DIGITS = ["1", "2", "3", "4", "5", "6", "7", "8", "9"];

export const VIDEO_KEY_BINDINGS: readonly KeyBinding[] = [
  {
    id: "video.switchAngle",
    keys: DIGITS,
    physical: true,
    displayKeys: "1–9",
    remappable: false,
    noRepeat: true,
    notes:
      "1–9 by key position, number pad too. Where that key types a shortcut on your layout (AZERTY -), hold Shift for the camera. Playing: from the playhead until the next key, a pause, a seek or Esc. Paused: from the playhead to the next cut. With a range selected: over the range. While reviewing or with a shot selected: that shot's angle",
  },
  {
    id: "video.previewAngle",
    keys: DIGITS,
    physical: true,
    displayKeys: "1–9",
    remappable: false,
    bareKey: false,
    requireAlt: true,
    release: true,
    notes:
      "Alt+1–9. Chrome on Linux may keep Alt+1–8 for tab switching (desktop app unaffected)",
  },
  {
    id: "video.togglePicture",
    keys: ["V"],
    bareKey: true,
    requireShift: true,
    noRepeat: true,
    notes: "Shift+V: Edit stage, on a project with video",
  },
  {
    id: "video.wide",
    keys: ["W"],
    requireShift: false,
    noRepeat: true,
    notes: "Same rules as 1–9",
  },
  {
    id: "video.grid",
    keys: ["G"],
    requireShift: false,
    noRepeat: true,
    notes: "G again cycles 2-up, 3-up, 4-up",
  },
  {
    id: "video.endLivePin",
    keys: ["Escape"],
    notes: "Keeps what was switched up to the playhead",
  },
  {
    id: "video.endReview",
    keys: ["Escape"],
    notes: "Stops stepping through the director's switches",
  },
  {
    id: "video.reviewPrev",
    keys: ["ArrowLeft"],
    requireShift: false,
    notes: "Goes back one unreviewed switch and plays it",
  },
  {
    id: "video.reviewNext",
    keys: ["ArrowRight"],
    requireShift: false,
    notes:
      "Goes on to the next unreviewed switch and plays it. Does not mark it",
  },
  {
    id: "video.markReviewed",
    keys: ["Enter"],
    requireShift: false,
    noRepeat: true,
    notes: "Keeps this switch and goes to the next",
  },
];

export const VIDEO_SHEET_SHORTCUTS: readonly string[] = [
  ...VIDEO_KEY_BINDINGS.map((cmd) => cmd.id).filter(
    (id) => id !== "video.togglePicture",
  ),
  "transport.togglePlay",
];
