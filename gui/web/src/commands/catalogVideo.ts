import type { CommandDef } from "./types";

export const VIDEO_COMMANDS: Record<string, CommandDef> = {
  "video.switchAngle": {
    id: "video.switchAngle",
    category: "video",
    label: "Switch to camera",
    keywords: ["camera", "angle", "program", "cut"],
    when: "programKeysActive",
    notes:
      "Shows camera 1 to 9 from the playhead, or over the selected range or shot. 1–9 by key position.",
    mutates: true,
  },
  "video.previewAngle": {
    id: "video.previewAngle",
    category: "video",
    label: "Preview camera while held",
    keywords: ["camera", "angle", "audition"],
    when: "programKeysActive",
    notes:
      "Shows a camera in the Monitor while the key is held. Writes nothing.",
    paletteRunnable: false,
  },
  "video.wide": {
    id: "video.wide",
    category: "video",
    label: "Switch to the wide",
    keywords: ["camera", "angle", "program", "wide shot"],
    when: "programKeysActive",
    notes: "Shows the wide camera, with the same targets as Switch to camera.",
    mutates: true,
  },
  "video.grid": {
    id: "video.grid",
    category: "video",
    label: "Switch to a grid",
    keywords: ["camera", "layout", "program", "split", "2-up"],
    when: "programKeysActive",
    notes:
      "Shows a grid of cameras; each press moves to the next of 2-up, 3-up and 4-up.",
    mutates: true,
  },
  "video.togglePin": {
    id: "video.togglePin",
    category: "video",
    label: "Pin or unpin the shot",
    keywords: ["camera", "shot", "pin", "unpin", "director"],
    when: "shotSelected",
    notes:
      "Pins the selected shot to its camera so the director leaves it alone, or gives a pinned shot back.",
    mutates: true,
  },
  "video.setShotAngle": {
    id: "video.setShotAngle",
    category: "video",
    label: "Change a shot's angle",
    keywords: ["camera", "shot", "angle", "wide", "grid"],
    when: "shotSelected",
    notes:
      "Shows another camera, the wide or a grid in the selected shot and pins it.",
    paletteRunnable: false,
    mutates: true,
  },
  "video.endLivePin": {
    id: "video.endLivePin",
    category: "video",
    label: "End live switch",
    keywords: ["camera", "stop", "program"],
    when: "programLivePin",
    notes: "Keeps what was switched up to the playhead. Esc.",
    mutates: true,
  },
};
