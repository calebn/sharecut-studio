import { describe, expect, it } from "vitest";
import { PCM_WAV_HEADER_BYTES } from "../audio/wavHeader";
import { shortfallSentence, takeShortfalls } from "./recoveryShortfall";
import type { SegmentAckRow } from "./saveStatus";

const PCM_BYTES_PER_MS = 96;

function row(
  over: Partial<SegmentAckRow> & { durationMs?: number } = {},
): SegmentAckRow {
  const { durationMs = 65_000, ...rest } = over;
  return {
    take_index: 0,
    segment_index: 0,
    participant_id: "p_guest",
    acked_parts: [0],
    file_ack: true,
    join_offset_ms: 0,
    byte_length: PCM_WAV_HEADER_BYTES + durationMs * PCM_BYTES_PER_MS,
    ...rest,
  };
}

const oneTake = [{ take_index: 0, recording_ms: 65_000 }];

describe("takeShortfalls", () => {
  it("is empty when the files cover the take", () => {
    expect(takeShortfalls(oneTake, [row()], "p_guest")).toEqual([]);
  });

  it("reads kept against take length when the mic dropped mid-take", () => {
    const rows = [
      row({ durationMs: 20_000 }),
      row({ segment_index: 1, join_offset_ms: 40_000, durationMs: 25_000 }),
    ];
    expect(takeShortfalls(oneTake, rows, "p_guest")).toEqual([
      { kind: "partly-saved", take: 1, keptSec: 45, takeSec: 65 },
    ]);
  });

  it("counts audio lost at the end of the take", () => {
    expect(
      takeShortfalls(oneTake, [row({ durationMs: 30_000 })], "p_guest"),
    ).toEqual([{ kind: "partly-saved", take: 1, keptSec: 30, takeSec: 65 }]);
  });

  it("calls a take whose files hold only a header not recorded", () => {
    expect(
      takeShortfalls(
        oneTake,
        [row({ byte_length: PCM_WAV_HEADER_BYTES })],
        "p_guest",
      ),
    ).toEqual([{ kind: "not-recorded", take: 1 }]);
  });

  it("does not count time before the first saved audio when the consent time is unknown", () => {
    expect(
      takeShortfalls(
        oneTake,
        [row({ join_offset_ms: 20_000, durationMs: 45_000 })],
        "p_guest",
      ),
    ).toEqual([]);
  });

  it("counts a mic that started late once the consent time is known", () => {
    const takes = [{ take_index: 0, recording_ms: 65_000, consent_lead_ms: 0 }];
    expect(
      takeShortfalls(
        takes,
        [row({ join_offset_ms: 20_000, durationMs: 45_000 })],
        "p_guest",
      ),
    ).toEqual([{ kind: "partly-saved", take: 1, keptSec: 45, takeSec: 65 }]);
  });

  it("does not count time before the guest consented", () => {
    const takes = [
      { take_index: 0, recording_ms: 65_000, consent_lead_ms: 20_000 },
    ];
    expect(
      takeShortfalls(
        takes,
        [row({ join_offset_ms: 20_000, durationMs: 45_000 })],
        "p_guest",
      ),
    ).toEqual([]);
  });

  it("does not count the time the guest had declined", () => {
    const takes = [
      {
        take_index: 0,
        recording_ms: 65_000,
        consent_lead_ms: 0,
        declined_spans: [{ start_ms: 20_000, duration_ms: 20_000 }],
      },
    ];
    const rows = [
      row({ durationMs: 20_000 }),
      row({ segment_index: 1, join_offset_ms: 40_000, durationMs: 25_000 }),
    ];
    expect(takeShortfalls(takes, rows, "p_guest")).toEqual([]);
  });

  it("says nothing for a take with a row of unknown size", () => {
    expect(
      takeShortfalls(
        oneTake,
        [
          row({ durationMs: 10_000 }),
          row({ segment_index: 1, byte_length: null }),
        ],
        "p_guest",
      ),
    ).toEqual([]);
  });

  it("ignores other people's rows and lists every short take in order", () => {
    const takes = [
      { take_index: 1, recording_ms: 65_000 },
      { take_index: 0, recording_ms: 65_000 },
    ];
    const rows = [
      row({ take_index: 1, durationMs: 30_000 }),
      row({ take_index: 0, byte_length: PCM_WAV_HEADER_BYTES }),
      row({ participant_id: "p_other", take_index: 0 }),
    ];
    expect(takeShortfalls(takes, rows, "p_guest")).toEqual([
      { kind: "not-recorded", take: 1 },
      { kind: "partly-saved", take: 2, keptSec: 30, takeSec: 65 },
    ]);
  });
});

describe("shortfallSentence", () => {
  it("names the take and what reached the project", () => {
    expect(
      shortfallSentence({
        kind: "partly-saved",
        take: 2,
        keptSec: 190,
        takeSec: 240,
      }),
    ).toBe("Part of take 2 is missing: 3:10 of 4:00 is saved.");
    expect(shortfallSentence({ kind: "not-recorded", take: 1 })).toBe(
      "Take 1 wasn't recorded on this device.",
    );
  });
});
