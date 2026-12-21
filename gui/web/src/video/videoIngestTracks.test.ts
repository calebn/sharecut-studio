import { describe, expect, it } from "vitest";
import { sampleTrack } from "../test/fixtures";
import {
  extractDialogueTrackOptions,
  resolveTrackDisplayName,
} from "./videoIngestTracks";

describe("videoIngestTracks", () => {
  it("keeps only dialogue tracks, scrubs control chars, deduplicates, and resolves labels", () => {
    const tracks = [
      sampleTrack({
        id: "trk-intro",
        label: "Intro Sting",
        role: "intro",
        speaker: "Intro",
      }),
      sampleTrack({
        id: "trk-music",
        label: "Theme",
        role: "music",
        speaker: "Band",
      }),
      sampleTrack({
        id: "trk-sfx",
        label: "Whoosh",
        role: "sfx",
        speaker: null,
      }),
      sampleTrack({
        id: "trk-outro",
        label: "Outro",
        role: "outro",
        speaker: null,
      }),
      sampleTrack({
        id: "trk-bad",
        label: "Bad ID",
        role: "dialogue",
        speaker: "Bad",
      }),
      {
        ...sampleTrack({
          id: "trk-host",
          label: "Host Mic",
          role: "dialogue",
          speaker: "Ada\n\u0000\u007f Lovelace",
        }),
      },
      sampleTrack({
        id: "trk-host",
        label: "Duplicate",
        role: "dialogue",
        speaker: "Duplicate Speaker",
      }),
      sampleTrack({
        id: "trk-guest",
        label: "Guest\tMic\u009b",
        role: "dialogue",
        speaker: "   ",
      }),
      sampleTrack({
        id: "trk-plain",
        label: "\u0007\n",
        role: "dialogue",
        speaker: null,
      }),
      sampleTrack({
        id: "   ",
        label: "Blank ID",
        role: "dialogue",
        speaker: "Nobody",
      }),
    ];
    // Mutate only the bad ID case cleanly with control character
    tracks[4] = { ...tracks[4]!, id: "bad\nid" };

    const options = extractDialogueTrackOptions(tracks);
    expect(options).toEqual([
      { id: "trk-host", label: "Ada Lovelace", speaker: "Ada Lovelace" },
      { id: "trk-guest", label: "Guest Mic", speaker: "" },
      { id: "trk-plain", label: "trk-plain", speaker: "" },
    ]);

    expect(extractDialogueTrackOptions(null)).toEqual([]);
    expect(extractDialogueTrackOptions(undefined)).toEqual([]);
    expect(extractDialogueTrackOptions([])).toEqual([]);

    expect(resolveTrackDisplayName("trk-host", options)).toBe("Ada Lovelace");
    expect(resolveTrackDisplayName(" trk-guest ", options)).toBe("Guest Mic");
    expect(resolveTrackDisplayName("trk-unknown", options)).toBe("trk-unknown");
    expect(resolveTrackDisplayName("trk-host")).toBe("trk-host");
    expect(resolveTrackDisplayName("", options)).toBe("");
  });
});
