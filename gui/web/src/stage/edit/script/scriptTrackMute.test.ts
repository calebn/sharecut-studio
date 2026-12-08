import { describe, expect, it } from "vitest";
import { scriptUtterance, scriptWord } from "../../../test/scriptHostKit";
import { scriptModelForInputs } from "./scriptHostModel";
import { mutedTrackKey, withTrackMute } from "./scriptTrackMute";

const tracks = [
  { id: "host", muted: false },
  { id: "guest", muted: true },
];

describe("mutedTrackKey", () => {
  it("names a track muted in the saved mix", () => {
    expect(mutedTrackKey(tracks, {}, {})).toBe("guest");
  });

  it("names a track muted for this listener only", () => {
    expect(mutedTrackKey([{ id: "host" }], { host: true }, {})).toBe("host");
  });

  it("leaves out a track silent only because another is soloed", () => {
    expect(
      mutedTrackKey([{ id: "host" }, { id: "guest" }], {}, { host: true }),
    ).toBe("");
  });

  it("keeps a saved mute that is also soloed", () => {
    expect(mutedTrackKey(tracks, {}, { guest: true })).toBe("guest");
  });

  it("sorts and joins several ids", () => {
    expect(
      mutedTrackKey(
        [
          { id: "b", muted: true },
          { id: "a", muted: true },
        ],
        {},
        {},
      ),
    ).toBe("a\nb");
  });
});

describe("withTrackMute", () => {
  const host = scriptModelForInputs({
    utterances: [
      scriptUtterance("host", "Maya", [scriptWord("hi", 0, 1)]),
      scriptUtterance("guest", "Anneke", [scriptWord("yo", 2, 3)]),
    ],
    boundaries: [],
    pending: [],
    tracks: [],
  });

  it("returns the same host when nothing is muted", () => {
    expect(withTrackMute(host, "")).toBe(host);
  });

  it("marks only the muted track's turns and keeps the others as they are", () => {
    const next = withTrackMute(host, "guest");
    const [first, second] = host.model.turns;
    expect(next.model.turns[0]).toBe(first);
    expect(next.model.turns[1]).toEqual({ ...second, trackMuted: true });
    expect(next.texts).toBe(host.texts);
    expect(next.unsure).toBe(host.unsure);
  });
});
