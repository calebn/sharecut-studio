import type { CommandDef } from "./types";

export const ROOM_TONE_COMMANDS: Record<string, CommandDef> = {
  "track.extractRoomTone": {
    id: "track.extractRoomTone",
    mutates: true,
    category: "edit",
    label: "Extract room tone",
    keywords: ["ambience", "noise floor", "silence", "fill", "bed"],
    when: "editStageTrackInspector",
    notes:
      "Cuts a room-tone bed from the inspector track's own quiet stretch (args { trackId? }); later fills use it. ExtractRoomToneBed, one undo step; a recorded bed is left alone",
  },
  "track.clearRoomTone": {
    id: "track.clearRoomTone",
    mutates: true,
    category: "edit",
    label: "Remove extracted room tone",
    keywords: ["ambience", "noise floor", "bed"],
    when: "editStageTrackInspector",
    notes:
      "Takes the cut room-tone bed off the inspector track (args { trackId? }); a recorded bed is never removed. ClearExtractedRoomToneBed, one undo step",
  },
  "track.replaceRoomTone": {
    id: "track.replaceRoomTone",
    mutates: true,
    category: "edit",
    label: "Use room tone from a session",
    variants: ["Use this room tone"],
    keywords: ["ambience", "noise floor", "bed", "recorded", "session"],
    when: "editStageTrackInspector",
    paletteRunnable: false,
    notes:
      "Gives the inspector track the room tone a record session kept (args { trackId?, sessionId, participantId }); the earlier bed returns with Undo. ReplaceRoomToneBed, one undo step",
  },
  "track.keepRoomTone": {
    id: "track.keepRoomTone",
    announcesRefusal: true,
    category: "edit",
    label: "Keep current room tone",
    variants: ["Keep current"],
    keywords: ["ambience", "noise floor", "bed", "recorded", "session"],
    when: "editStageTrackInspector",
    paletteRunnable: false,
    notes:
      "Keeps the inspector track's room tone over a record session's new bed (args { trackId?, sessionId, participantId }); the new bed stays available to Use room tone from a session. KeepRoomToneBed, no project change and no undo step",
  },
};
