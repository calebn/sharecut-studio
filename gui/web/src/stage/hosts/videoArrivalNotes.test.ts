import { describe, expect, it } from "vitest";
import type { RecordSnapshot, VideoArrival } from "../../record";
import { recordParticipant, recordSnapshot } from "../../test/fixtures";
import { videoArrivalNotes } from "./videoArrivalNotes";

const snapshot = recordSnapshot({
  participants: ["Ann", "Bob", "Cy"].map((display_name, i) =>
    recordParticipant({ participant_id: `g${String(i + 1)}`, display_name }),
  ),
});

const from = (
  participantId: string,
  over: Partial<VideoArrival> = {},
): VideoArrival => ({
  participantId,
  bytes: 1_200_000_000,
  state: "arriving",
  diskFull: false,
  again: false,
  ...over,
});

const texts = (...arrivals: VideoArrival[]) =>
  videoArrivalNotes(arrivals, snapshot).rows.map((row) => row.text);
const spoken = (...arrivals: VideoArrival[]) =>
  videoArrivalNotes(arrivals, snapshot).spoken;
describe("videoArrivalNotes", () => {
  it.each<[string, VideoArrival[], string[]]>([
    ["nobody", [], []],
    [
      "one guest",
      [from("g1")],
      ["Ann's video is coming in, 1.2 GB so far. Keep this page open."],
    ],
    [
      "one guest's first part",
      [from("g1", { bytes: 0 })],
      ["Ann's video is coming in. Keep this page open."],
    ],
    [
      "several guests",
      [from("g1"), from("g2"), from("g3")],
      [
        "Video from Ann, Bob and Cy is coming in, 3.6 GB so far. Keep this page open.",
      ],
    ],
    [
      "one that stopped beside one that didn't",
      [from("g1", { state: "stopped" }), from("g2")],
      [
        "Bob's video is coming in, 1.2 GB so far. Keep this page open.",
        "Ann's video stopped coming in after 1.2 GB. The rest is still on Ann's device, and it goes on when their page is open in the room.",
      ],
    ],
    [
      "a full computer",
      [from("g1", { state: "stopped", diskFull: true, bytes: 0 })],
      [
        "Ann's video stopped coming in because this computer is out of space. Free up some space and it goes on by itself.",
      ],
    ],
    ["one between two parts", [from("g1", { state: "quiet" })], []],
    ["someone the room doesn't list", [from("g9")], []],
  ])("says it for %s", (_, arrivals, lines) => {
    expect(texts(...arrivals)).toEqual(lines);
  });

  it("says how much is to go once the take has stopped and every page has said", () => {
    const row = (
      state: RecordSnapshot["state"],
      video_left: Record<string, number | null>,
      ...arrivals: VideoArrival[]
    ) => {
      const take = {
        take_index: 0,
        session_start_wall_ms: 0,
        session_start_iso: "",
        pauses: [],
        consented_participant_ids: [],
        video_left,
      };
      return videoArrivalNotes(arrivals, { ...snapshot, state, takes: [take] })
        .rows[0]?.text;
    };
    const left = { g1: 300_000_000 };
    const both = [from("g1"), from("g2")];
    expect(row("stopped", left, from("g1"))).toBe(
      "Ann's video is coming in, 1.2 GB so far, up to 300 MB to go. Keep this page open.",
    );
    expect(row("stopped", { ...left, g2: 100_000_000 }, ...both)).toBe(
      "Video from Ann and Bob is coming in, 2.4 GB so far, up to 400 MB to go. Keep this page open.",
    );
    for (const unsaid of [left, { ...left, g2: null }]) {
      expect(row("stopped", unsaid, ...both)).toBe(
        "Video from Ann and Bob is coming in, 2.4 GB so far. Keep this page open.",
      );
    }
    expect(row("recording", left, from("g1"))).toBe(
      "Ann's video is coming in, 1.2 GB so far. Keep this page open.",
    );
  });

  it("reads aloud once that a guest's video comes in, whoever else's does", () => {
    const ann = {
      key: "video-arriving-g1",
      text: "Ann's video is coming in. Keep this page open.",
    };
    const bob = {
      key: "video-arriving-g2",
      text: "Bob's video is coming in. Keep this page open.",
    };
    expect(spoken(from("g1"))).toEqual([ann]);
    expect(spoken(from("g1", { bytes: 2_000_000_000 }))).toEqual([ann]);
    expect(spoken(from("g1"), from("g2"))).toEqual([ann, bob]);
    expect(spoken(from("g1", { state: "quiet" }), from("g2"))).toEqual([bob]);
    expect(spoken(from("g1", { again: true }), from("g2"))).toEqual([bob]);
  });

  it("reads aloud each time that one stopped", () => {
    expect(spoken(from("g1", { state: "stopped", again: true }))).toEqual([
      {
        key: "video-stopped-g1",
        text: "Ann's video stopped coming in after 1.2 GB. The rest is still on Ann's device, and it goes on when their page is open in the room.",
      },
    ]);
  });
});
