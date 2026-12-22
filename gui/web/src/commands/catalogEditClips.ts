import type { CommandDef } from "./types";

export const EDIT_CLIP_COMMANDS: Record<string, CommandDef> = {
  "edit.selectWord": {
    id: "edit.selectWord",
    category: "edit",
    label: "Select word",
    shortLabel: "Select",
    when: "editStage",
    paletteRunnable: false,
    notes: "Select in the phone action dock, after a tap on a Script word",
  },
  "edit.restoreClipBleed": {
    id: "edit.restoreClipBleed",
    mutates: true,
    category: "edit",
    label: "Restore original audio",
    when: "hostProjectLoaded",
    paletteRunnable: false,
    notes: "Restore the selected automatic region in this clip. Host only.",
  },
  "edit.trimClipEdge": {
    id: "edit.trimClipEdge",
    mutates: true,
    category: "edit",
    label: "Trim clip edge",
    when: "focusedTrimHandle",
    paletteRunnable: false,
    notes: "Pointer or focused keyboard trim handles (10 ms; Shift 100 ms)",
  },
  "edit.rollClipJoin": {
    id: "edit.rollClipJoin",
    mutates: true,
    category: "edit",
    label: "Roll clip join",
    when: "canApplyPass12",
    paletteRunnable: false,
    notes: "Join diamond + transcript boundary roll both edges",
  },
  "edit.setClipFade": {
    id: "edit.setClipFade",
    mutates: true,
    category: "edit",
    label: "Set clip fade",
    when: "focusedFadeHandle",
    paletteRunnable: false,
    notes:
      "Pointer or focused keyboard fade handles (1 ms; Shift 10 ms) and paired sliders in Clip inspector",
  },
  "edit.setClipGain": {
    id: "edit.setClipGain",
    mutates: true,
    category: "edit",
    label: "Set clip gain",
    when: "canApplyPass12",
    paletteRunnable: false,
    notes:
      "Gain field in the clip inspector (-60 to +12 dB, 0.5 dB steps); with several clips selected it adjusts each by the relative delta",
  },
  "edit.setClipAutoReduction": {
    id: "edit.setClipAutoReduction",
    mutates: true,
    category: "edit",
    label: "Set clip auto reduction",
    when: "canApplyPass12",
    paletteRunnable: false,
    notes:
      "Auto reduction switch in the clip inspector turns automatic audio reduction on or off for one clip",
  },
  "edit.setClipJoin": {
    id: "edit.setClipJoin",
    mutates: true,
    category: "edit",
    label: "Set clip join",
    when: "canApplyPass12",
    paletteRunnable: false,
    notes:
      "Join type on the Seam bar and in the clip inspector, Length in the clip inspector and the Seam sheet; the timeline Seam diamond opens the bar",
  },
  "edit.moveClips": {
    id: "edit.moveClips",
    mutates: true,
    category: "edit",
    label: "Move clips",
    when: "canApplyPass12",
    paletteRunnable: false,
    notes:
      "Args: { clips: non-empty list } — Clip inspector Apply move or pointer body drag; one clip or a multi-selection. Inspector placementToken is rechecked inside the mutation queue.",
  },
};
