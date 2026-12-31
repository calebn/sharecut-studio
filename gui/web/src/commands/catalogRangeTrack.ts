import type { CommandDef } from "./types";

export const RANGE_PLAY_EDIT_COMMANDS: Record<string, CommandDef> = {
  "range.play": {
    id: "range.play",
    category: "edit",
    label: "Play range",
    shortLabel: "Play",
    when: "hasProject",
  },
  "range.cut": {
    id: "range.cut",
    mutates: true,
    category: "edit",
    label: "Cut selected range",
    shortLabel: "Cut",
    keywords: ["remove", "delete"],
    when: "editStageOrRangeSuggest",
  },
  "range.mute": {
    id: "range.mute",
    mutates: true,
    category: "edit",
    label: "Mute selected range",
    shortLabel: "Mute",
    keywords: ["silence"],
    when: "editStageOrRangeSuggest",
  },
};

export const RANGE_ACTION_COMMANDS: Record<string, CommandDef> = {
  "range.fillRoomTone": {
    id: "range.fillRoomTone",
    mutates: true,
    category: "edit",
    label: "Fill range with room tone",
    shortLabel: "Fill room tone",
    keywords: ["silence", "gap", "ambience", "noise floor"],
    when: "editStage",
  },
  "range.moveSpeakerLane": {
    id: "range.moveSpeakerLane",
    mutates: true,
    category: "edit",
    label: "Move to speaker",
    keywords: ["lane", "split", "attribution"],
    when: "hasProject",
    paletteRunnable: false,
    notes:
      "Args: { toLaneId }. The Action bar's More menu shows Move to {speaker} on one split lane",
  },
  "range.comment": {
    id: "range.comment",
    category: "edit",
    label: "Comment on range",
    shortLabel: "Comment",
    when: "canComment",
  },
  "range.bounce": {
    id: "range.bounce",
    category: "edit",
    label: "Export selected range",
    shortLabel: "Export",
    keywords: ["render", "mixdown", "bounce"],
    when: "hostProjectLoaded",
  },
  "range.arm": {
    id: "range.arm",
    category: "edit",
    label: "Select a range",
    shortLabel: "Select range",
    when: "canArmRange",
  },
};

export const TRACK_MIX_COMMANDS: Record<string, CommandDef> = {
  "track.selectAll": {
    id: "track.selectAll",
    category: "edit",
    label: "Select all tracks",
    when: "timelineFocused",
    notes: "Mod+A: target every track for blade / mute / solo",
  },
  "track.deselectAll": {
    id: "track.deselectAll",
    category: "edit",
    label: "Deselect all tracks",
    when: "timelineFocused",
    notes: "Mod+Shift+A: empty targeting (blade all dialogue)",
  },
  "track.muteToggle": {
    id: "track.muteToggle",
    mutates: true,
    category: "edit",
    label: "Toggle track mute",
    keywords: ["silence"],
    when: "timelineSurface",
    notes:
      "Mute (edit.mute) on one or more selected tracks: saved mix mute (SetTrackMute) for the host and editors; listen-only mute for other guests. Mutes all while any plays, else unmutes all (Args: { trackId? }, that track only)",
  },
  "track.setVolume": {
    id: "track.setVolume",
    mutates: true,
    category: "edit",
    label: "Set track volume",
    keywords: ["gain", "level", "fader"],
    when: "canEditMix",
    paletteRunnable: false,
    notes:
      "Args: { trackId?, db }: SetTrackFader, the saved volume on top of staging gain (-60 to +12 dB)",
  },
  "track.soloToggle": {
    id: "track.soloToggle",
    category: "edit",
    label: "Toggle track solo",
    keywords: ["isolate"],
    when: "timelineSurface",
    notes:
      "Shift+S: listen-only solo for every selected track, never saved in the mix (Args: { trackId? }, that track only)",
  },
  "track.clearSolo": {
    id: "track.clearSolo",
    category: "edit",
    label: "Clear solo",
    when: "timelineSurface",
    notes:
      "Unsolo every track: the Solo on chip above the track headers, phone status row and Mix sheet (listen-only, no key)",
  },
};

export const TRACK_STRUCTURE_COMMANDS: Record<string, CommandDef> = {
  "track.add": {
    id: "track.add",
    mutates: true,
    category: "edit",
    label: "New track",
    keywords: ["create", "lane"],
    when: "editStageIngest",
    notes: "Commands and shortcuts only",
  },
  "track.remove": {
    id: "track.remove",
    mutates: true,
    category: "edit",
    label: "Remove track",
    keywords: ["delete", "lane"],
    when: "editStageTrackInspector",
    notes:
      "Backspace/Delete when inspector track selected; RemoveTrack, with an Undo toast. Menu/inspector use skipWhen + trackId args.",
  },
  "track.mergeLane": {
    id: "track.mergeLane",
    mutates: true,
    category: "edit",
    label: "Merge speaker tracks",
    keywords: ["lane", "split", "same person", "join"],
    when: "hasProject",
    paletteRunnable: false,
    notes:
      "Args: { trackId, intoTrackId }. A Source card's More menu shows Merge {speaker} into {speaker} for the tracks of one speaker split; MergeSpeakerLane, with an Undo toast",
  },
  "track.splitSpeakers": {
    id: "track.splitSpeakers",
    mutates: true,
    category: "edit",
    label: "Split speakers…",
    keywords: ["speakers", "one track", "interview", "room mic", "per person"],
    when: "editStageSplitSpeakers",
    notes:
      "Opens Prepare in the Split speakers panel for the inspector track (args { trackId? }); supports voice count (2 to 8), optional names and samples, Find voices preview, and 1-undo Apply split",
  },
  "track.extractBleed": {
    id: "track.extractBleed",
    mutates: true,
    category: "edit",
    label: "Extract bleed from mixed tracks",
    keywords: [
      "debleed",
      "bleed",
      "separate",
      "combined call",
      "peer",
      "spill",
    ],
    when: "hostProjectLoaded",
    notes:
      "Separates strong bleed from mixed tracks on the host; undoable from History",
  },
};

export const TRACK_ARRANGE_COMMANDS: Record<string, CommandDef> = {
  "track.duckUnderSpeech": {
    id: "track.duckUnderSpeech",
    mutates: true,
    category: "edit",
    label: "Duck music under speech",
    keywords: [
      "duck",
      "ducking",
      "music",
      "lower",
      "volume",
      "level",
      "dialogue",
    ],
    when: "hostProjectLoaded",
    notes:
      "Lowers every music track while people speak. Plans with a dry run, then applies that plan (args { planToken? } from the inspector row). ApplyDucking, one undo step for all tracks; after a cut the next mix lays the dips where the speech is now, unless you edited one",
  },
  "track.reorder": {
    id: "track.reorder",
    mutates: true,
    category: "edit",
    label: "Reorder track",
    when: "editStageIngest",
    paletteRunnable: false,
    notes: "Args: { trackId?, index }: ReorderTrack; drag headers use skipWhen",
  },
  "track.moveUp": {
    id: "track.moveUp",
    mutates: true,
    category: "edit",
    label: "Move track up",
    when: "editStageMoveSelectedTrackUp",
    notes: "ArrowUp: inspector track one lane up",
  },
  "track.moveDown": {
    id: "track.moveDown",
    mutates: true,
    category: "edit",
    label: "Move track down",
    when: "editStageMoveSelectedTrackDown",
    notes: "ArrowDown: inspector track one lane down",
  },
};
