import { beforeEach, describe, expect, it, vi } from "vitest";
import { submitDocumentCommand } from "../api";
import { parseProgramReply, sendProgramCommand } from "./programCommands";

vi.mock("../api", () => ({ submitDocumentCommand: vi.fn() }));

const PATH = "/episodes/ep/episode.sharecut";

const envelope = (result: Record<string, unknown>, extra = {}) => ({
  command: { payload: { result } },
  ...extra,
});

beforeEach(() => {
  vi.mocked(submitDocumentCommand).mockReset();
});

describe("sendProgramCommand", () => {
  it("sends each Program command under its document command type with the built payload", async () => {
    vi.mocked(submitDocumentCommand).mockResolvedValue(
      envelope({ changed: true }),
    );
    await sendProgramCommand(PATH, {
      kind: "pin",
      payload: { cam: "camA", start: 1, end: 4 },
    });
    await sendProgramCommand(PATH, {
      kind: "angle",
      payload: { shot_id: "s1", cam: "camB", also: ["camA"] },
    });
    await sendProgramCommand(PATH, {
      kind: "unpin",
      payload: { shot_ids: ["s1"] },
    });
    await sendProgramCommand(PATH, {
      kind: "review",
      payload: { shot_ids: ["s2", "s3"] },
    });
    await sendProgramCommand(PATH, { kind: "review", payload: {} });
    await sendProgramCommand(PATH, {
      kind: "pin",
      payload: { cam: "camA", start: 2 },
    });
    await sendProgramCommand(PATH, { kind: "mode", payload: { mode: "auto" } });

    expect(vi.mocked(submitDocumentCommand).mock.calls).toEqual([
      [PATH, "PinShot", { cam: "camA", start: 1, end: 4 }],
      [PATH, "SetShotAngle", { shot_id: "s1", cam: "camB", also: ["camA"] }],
      [PATH, "UnpinShots", { shot_ids: ["s1"] }],
      [PATH, "MarkShotsReviewed", { shot_ids: ["s2", "s3"] }],
      [PATH, "MarkShotsReviewed", {}],
      [PATH, "PinShot", { cam: "camA", start: 2 }],
      [PATH, "SetProgramMode", { mode: "auto" }],
    ]);
  });

  it("returns the parsed reply and lets a refusal reach the caller", async () => {
    vi.mocked(submitDocumentCommand).mockResolvedValueOnce(
      envelope(
        {
          changed: true,
          switch_count: 3,
          summary: "Director made 3 switches",
          still_locked: ["s4"],
          shot_id: "s9",
          shot_start_sec: 2,
          shot_end_sec: 7.5,
        },
        { history_head_id: "head-3" },
      ),
    );
    await expect(
      sendProgramCommand(PATH, { kind: "mode", payload: { mode: "auto" } }),
    ).resolves.toEqual({
      changed: true,
      switchCount: 3,
      summary: "Director made 3 switches",
      stillLocked: ["s4"],
      queued: false,
      shotId: "s9",
      shotSpan: [2, 7.5],
      historyHead: "head-3",
    });

    vi.mocked(submitDocumentCommand).mockRejectedValueOnce(new Error("nope"));
    await expect(
      sendProgramCommand(PATH, { kind: "mode", payload: { mode: "manual" } }),
    ).rejects.toThrow("nope");
  });
});

describe("parseProgramReply", () => {
  it("reads a queued or partial reply as unchanged", () => {
    expect(parseProgramReply({ queued: true })).toEqual({
      changed: false,
      switchCount: 0,
      summary: "",
      stillLocked: [],
      queued: true,
      shotId: null,
      shotSpan: null,
      historyHead: null,
    });
    expect(
      parseProgramReply(envelope({ changed: "yes", still_locked: [1, "a"] })),
    ).toEqual({
      changed: false,
      switchCount: 0,
      summary: "",
      stillLocked: ["a"],
      queued: false,
      shotId: null,
      shotSpan: null,
      historyHead: null,
    });
    expect(parseProgramReply(envelope({ shot_id: 4 })).shotId).toBeNull();
  });
});
