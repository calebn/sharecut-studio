import { describe, expect, it } from "vitest";
import { recordParticipant, recordSnapshot } from "../test/fixtures";
import type { SegmentAckRow } from "./saveStatus";
import { takeInputs } from "./takeInputs";

const host = recordParticipant({
  participant_id: "p_host",
  role: "host",
  display_name: "Hana",
});
const guest = recordParticipant({
  participant_id: "p_g",
  display_name: "Bo",
  consented_wall_ms: 0,
});

const wav = (ms: number) => 44 + 96 * ms;

const row = (over: Partial<SegmentAckRow> = {}): SegmentAckRow => ({
  participant_id: "p_g",
  acked_parts: [],
  take_index: 0,
  segment_index: 0,
  file_ack: true,
  byte_length: wav(60_000),
  join_offset_ms: 0,
  ...over,
});

const stopped = (
  reports: Record<string, number> | undefined,
  consentedWallMs = 0,
) =>
  recordSnapshot({
    state: "stopped",
    take_index: 0,
    participants: [host, { ...guest, consented_wall_ms: consentedWallMs }],
    takes: [
      {
        take_index: 0,
        session_start_wall_ms: 0,
        session_start_iso: "t",
        stopped_wall_ms: 60_000,
        pauses: [],
        consented_participant_ids: ["p_g"],
        ...(reports ? { segment_reports: reports } : {}),
      },
    ],
  });

describe("takeInputs per-person status", () => {
  it("reads a consented person who reported no segments and sent none as not recorded", () => {
    expect(takeInputs(stopped({ p_g: 0 }))[0]?.people[0]?.status).toBe(
      "not-recorded",
    );
  });

  it("keeps waiting for a person who has not reported yet", () => {
    expect(takeInputs(stopped(undefined))[0]?.people[0]?.status).toBe(
      "waiting",
    );
  });

  it("does not call a person not recorded while the take is still open", () => {
    const snap = recordSnapshot({
      state: "recording",
      take_index: 0,
      participants: [host, guest],
      takes: [
        {
          take_index: 0,
          session_start_wall_ms: 0,
          session_start_iso: "t",
          pauses: [],
          consented_participant_ids: ["p_g"],
          segment_reports: { p_g: 0 },
        },
      ],
    });
    expect(takeInputs(snap)[0]?.people[0]?.status).toBe("waiting");
  });

  it("reads full coverage from the rows as saved", () => {
    expect(takeInputs(stopped({ p_g: 1 }), [row()])[0]?.people[0]?.status).toBe(
      "saved",
    );
  });

  it("reads a 19 s seam between acknowledged segments as partly saved", () => {
    const rows = [
      row({ byte_length: wav(30_000) }),
      row({
        segment_index: 1,
        byte_length: wav(11_000),
        join_offset_ms: 49_000,
      }),
    ];
    expect(takeInputs(stopped({ p_g: 2 }), rows)[0]?.people[0]).toMatchObject({
      status: "partly-saved",
      coverage: { keptSec: 41, takeSec: 60 },
    });
  });

  it("does not read the span before a mid-take consent as missing", () => {
    const rows = [row({ byte_length: wav(40_000), join_offset_ms: 20_000 })];
    expect(
      takeInputs(stopped({ p_g: 1 }, 20_000), rows)[0]?.people[0]?.status,
    ).toBe("saved");
  });

  it("measures a seam after a mid-take consent against the time since consent", () => {
    const rows = [
      row({ byte_length: wav(10_000), join_offset_ms: 20_000 }),
      row({
        segment_index: 1,
        byte_length: wav(11_000),
        join_offset_ms: 49_000,
      }),
    ];
    expect(
      takeInputs(stopped({ p_g: 2 }, 20_000), rows)[0]?.people[0],
    ).toMatchObject({
      status: "partly-saved",
      coverage: { keptSec: 21, takeSec: 40 },
    });
  });

  it("keeps a take partly saved after the person consents again for a later take", () => {
    const rows = [
      row({ byte_length: wav(30_000) }),
      row({
        segment_index: 1,
        byte_length: wav(11_000),
        join_offset_ms: 49_000,
      }),
    ];
    expect(
      takeInputs(stopped({ p_g: 2 }, 200_000), rows)[0]?.people[0],
    ).toMatchObject({
      status: "partly-saved",
      coverage: { keptSec: 41, takeSec: 60 },
    });
  });

  it("keeps a take partly saved when the person tapped Join again after the mic was lost in the same take", () => {
    const snap = recordSnapshot({
      state: "stopped",
      take_index: 0,
      participants: [host, { ...guest, consented_wall_ms: 300_000 }],
      takes: [
        {
          take_index: 0,
          session_start_wall_ms: 0,
          session_start_iso: "t",
          stopped_wall_ms: 600_000,
          pauses: [],
          consented_participant_ids: ["p_g"],
          segment_reports: { p_g: 1 },
        },
      ],
    });
    expect(
      takeInputs(snap, [row({ byte_length: wav(60_000) })])[0]?.people[0],
    ).toMatchObject({
      status: "partly-saved",
      coverage: { keptSec: 60, takeSec: 600 },
    });
  });

  it("reads acknowledged legacy rows that hold only the 44-byte header as not recorded", () => {
    expect(
      takeInputs(stopped({ p_g: 1 }), [row({ byte_length: 44 })])[0]?.people[0]
        ?.status,
    ).toBe("not-recorded");
  });

  it("keeps saving while a segment is still uploading, whatever the coverage", () => {
    const rows = [row({ file_ack: false, byte_length: wav(30_000) })];
    expect(takeInputs(stopped({ p_g: 1 }), rows)[0]?.people[0]?.status).toBe(
      "saving",
    );
  });
});

describe("takeInputs people who share a name", () => {
  it("names them by the room's label", () => {
    const [take] = takeInputs(
      recordSnapshot({
        ...stopped(undefined),
        participants: [host, { ...guest, display_label: "Bo (2)" }],
      }),
      [],
    );
    expect(take?.people.map((person) => person.name)).toContain("Bo (2)");
  });
});
