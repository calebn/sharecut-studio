import type { CommandDef } from "./types";

export const SEGMENT_COMMAND_DETAILS = {
  save: {
    category: "edit",
    label: "Save as segment",
    keywords: ["library", "intro", "outro", "sponsor", "sting", "reuse"],
    when: "editStageSaveSegment",
    notes:
      "Opens the Save as segment card for the selected clips or range. The Action bar's More menu and Commands and shortcuts offer it. Host only; the library is outside the project, so it has no Undo",
  },
  insert: {
    category: "edit",
    label: "Insert segment",
    keywords: ["library", "intro", "outro", "sponsor", "sting", "reuse", "add"],
    when: "editStageInsertSegment",
    notes:
      "Opens the Insert segment card: pick a library segment, a position (start, end or playhead) and whether the rest moves later, read the preview, then insert. The Action bar offers it at the playhead and in More for a clip or range; Commands and shortcuts also offers it. Host only; by default inserting moves later audio, except a music segment, which starts on Play over the episode, and Play over the episode adds it on new tracks without moving anything; either is one Undo step",
  },
  library: {
    category: "ui",
    label: "Segment library",
    keywords: ["segments", "kits", "intro", "outro", "sponsor", "reuse"],
    home: true,
    when: "canManageProjects",
    notes: "Opens the existing Segment library sheet from Home or a project",
  },
} satisfies Record<"save" | "insert" | "library", Omit<CommandDef, "id">>;
