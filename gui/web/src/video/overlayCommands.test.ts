import { afterEach, describe, expect, it, vi } from "vitest";
import { submitDocumentCommand } from "../api";
import type { OverlayTimesBase } from "../document/timesHead";
import {
  overlayCommandReply,
  overlayEntry,
} from "../test/videoOverlaysFixtures";
import { parseHistoryEntryId } from "../types/project";
import {
  type OverlayCommand,
  overlayCommandAt,
  overlayEditCommand,
  sendOverlayCommand,
} from "./overlayCommands";
import type { LowerThirdTextDraft } from "./videoOverlaysDraft";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  submitDocumentCommand: vi.fn(),
}));

const PATH = "/ep.sharecut";
const broll = overlayEntry({
  id: "ov-broll",
  kind: "broll",
  ref: "desk",
  start_sec: 10,
  end_sec: 14,
  z: 1,
});
const text: LowerThirdTextDraft = { name: "", subtitle: "", alignment: "left" };
const kept = {
  ref: "desk",
  startSec: 10,
  endSec: 14,
  z: 1,
  sourceStartSec: 0,
  sourceStartTyped: false,
  whole: null as boolean | null,
  sound: null as boolean | null,
  text,
};

afterEach(() => {
  vi.resetAllMocks();
});

describe("overlayEditCommand", () => {
  it.each<[string, Partial<typeof kept>, OverlayCommand | null]>([
    ["sends nothing when nothing changed", {}, null],
    [
      "moves when the length is kept",
      { startSec: 5, endSec: 9, z: 0 },
      { kind: "move", payload: { overlay_id: "ov-broll", start: 5, z: 0 } },
    ],
    [
      "trims the end that changed",
      { endSec: 16 },
      { kind: "trim", payload: { overlay_id: "ov-broll", end: 16 } },
    ],
    // Times that nobody touched stay out, because a cut can move them first.
    [
      "updates only the row",
      { z: 3 },
      { kind: "update", payload: { overlay_id: "ov-broll", z: 3 } },
    ],
    [
      "updates only the media",
      { ref: "wide" },
      { kind: "update", payload: { overlay_id: "ov-broll", ref: "wide" } },
    ],
    [
      "updates the length and the row in one step",
      { endSec: 16, z: 0 },
      { kind: "update", payload: { overlay_id: "ov-broll", end: 16, z: 0 } },
    ],
    [
      "updates the media and the place in one step",
      { ref: "wide", startSec: 5, endSec: 9 },
      {
        kind: "update",
        payload: { overlay_id: "ov-broll", ref: "wide", start: 5, end: 9 },
      },
    ],
    [
      "updates only how the picture fits",
      { whole: true },
      { kind: "update", payload: { overlay_id: "ov-broll", whole: true } },
    ],
    ["sends nothing for the fit it has", { whole: false }, null],
    [
      "lets b-roll play its sound",
      { sound: true },
      { kind: "update", payload: { overlay_id: "ov-broll", sound: true } },
    ],
    ["sends nothing for the sound it has", { sound: false }, null],
    [
      "updates where the clip starts",
      { sourceStartSec: 2.5 },
      {
        kind: "update",
        payload: { overlay_id: "ov-broll", source_start: 2.5 },
      },
    ],
  ])("%s", (_name, change, expected) => {
    expect(overlayEditCommand(broll, { ...kept, ...change })).toEqual(expected);
  });

  it("fills the frame again with one that shows whole in every shape", () => {
    const box = (aspect: "16:9" | "9:16" | "1:1") =>
      ({ aspect, cx: 0.5, cy: 0.5, zoom: 1, whole: true }) as const;
    const framing = {
      "16:9": box("16:9"),
      "9:16": box("9:16"),
      "1:1": box("1:1"),
    };
    const whole = { ...broll, framing };
    expect(overlayEditCommand(whole, { ...kept, whole: true })).toBeNull();
    expect(overlayEditCommand(whole, { ...kept, whole: false })).toEqual({
      kind: "update",
      payload: { overlay_id: "ov-broll", whole: false },
    });
  });

  it("saves what someone picked for one that shows whole in some shapes only", () => {
    const upright = {
      "9:16": { aspect: "9:16", cx: 0.5, cy: 0.5, zoom: 1, whole: true },
    } as const;
    const some = { ...broll, framing: upright };
    for (const whole of [true, false]) {
      expect(overlayEditCommand(some, { ...kept, whole })).toEqual({
        kind: "update",
        payload: { overlay_id: "ov-broll", whole },
      });
    }
    expect(overlayEditCommand(some, kept)).toBeNull();
    expect(overlayEditCommand(broll, { ...kept, whole: false })).toBeNull();
  });

  it("names the start in the clip again for another clip", () => {
    const later = { ...broll, source_start: 2 };
    const next = { ...kept, sourceStartSec: 2 };
    expect(overlayEditCommand(later, next)).toBeNull();
    expect(overlayEditCommand(later, { ...next, ref: "wide" })).toEqual({
      kind: "update",
      payload: { overlay_id: "ov-broll", ref: "wide", source_start: 2 },
    });
  });

  it("keeps a start in the clip that someone typed when the start is trimmed", () => {
    const next = { ...kept, startSec: 11 };
    expect(overlayEditCommand(broll, next)).toEqual({
      kind: "trim",
      payload: { overlay_id: "ov-broll", start: 11 },
    });
    expect(
      overlayEditCommand(broll, { ...next, sourceStartTyped: true }),
    ).toEqual({
      kind: "update",
      payload: { overlay_id: "ov-broll", start: 11, source_start: 0 },
    });
  });

  it("sends the text of a lower third that changed, and an empty name to show the speaker's", () => {
    const title = overlayEntry({
      id: "ov-title",
      kind: "lower_third",
      ref: "host",
      start_sec: 10,
      end_sec: 14,
      z: 1,
      name: "Dr. Rivera",
      subtitle: "Host",
      align: "right",
    });
    const same = {
      name: " Dr. Rivera ",
      subtitle: "Host",
      alignment: "right",
    } as const;
    const next = { ...kept, ref: "host", text: same };
    expect(overlayEditCommand(title, next)).toBeNull();
    expect(
      overlayEditCommand(title, {
        ...next,
        startSec: 11,
        endSec: 15,
        text: { ...same, name: "", alignment: "center" },
      }),
    ).toEqual({
      kind: "update",
      payload: {
        overlay_id: "ov-title",
        start: 11,
        end: 15,
        name: "",
        align: "center",
      },
    });
  });
});

describe("sendOverlayCommand", () => {
  it("sends each kind as its document command", async () => {
    vi.mocked(submitDocumentCommand).mockResolvedValue(overlayCommandReply());
    const overlay_id = "ov-1";
    const commands: OverlayCommand[] = [
      {
        kind: "add",
        payload: { kind: "still", ref: "card", start: 1, end: 2 },
      },
      { kind: "move", payload: { overlay_id, start: 3 } },
      { kind: "trim", payload: { overlay_id, end: 4 } },
      { kind: "update", payload: { overlay_id, ref: "wide" } },
      { kind: "remove", payload: { overlay_id } },
    ];
    for (const command of commands) await sendOverlayCommand(PATH, command);
    expect(vi.mocked(submitDocumentCommand).mock.calls).toEqual([
      [PATH, "AddOverlay", commands[0]?.payload],
      [PATH, "MoveOverlay", commands[1]?.payload],
      [PATH, "TrimOverlay", commands[2]?.payload],
      [PATH, "UpdateOverlay", commands[3]?.payload],
      [PATH, "RemoveOverlay", commands[4]?.payload],
    ]);
  });

  it("reads what changed, the undo target, and a queued reply", async () => {
    const command: OverlayCommand = {
      kind: "remove",
      payload: { overlay_id: "ov-1" },
    };
    vi.mocked(submitDocumentCommand)
      .mockResolvedValueOnce({ ...overlayCommandReply(), server_seq: 7 })
      .mockResolvedValueOnce({ queued: true });
    expect(await sendOverlayCommand(PATH, command)).toEqual({
      changed: true,
      queued: false,
      historyHead: "head-2",
      seq: 7,
    });
    expect(await sendOverlayCommand(PATH, command)).toEqual({
      changed: false,
      queued: true,
      historyHead: null,
      seq: null,
    });
  });
});

describe("overlayCommandAt", () => {
  const head = parseHistoryEntryId("then");
  const move: OverlayCommand = {
    kind: "move",
    payload: { overlay_id: "ov", start: 4 },
  };

  it("names the show that the times were read in, once", () => {
    const then = overlayCommandAt(move, head);
    expect(then.payload).toEqual({
      overlay_id: "ov",
      start: 4,
      times_head_id: "then",
    });
    expect(overlayCommandAt(then, parseHistoryEntryId("now"))).toEqual(then);
  });

  it.each<OverlayCommand>([
    { kind: "remove", payload: { overlay_id: "ov" } },
    { kind: "update", payload: { overlay_id: "ov", z: 1 } },
  ])("leaves a command without a time as it is", (command) => {
    expect(overlayCommandAt(command, head)).toEqual(command);
  });

  it("rebases add, move, trim, and update times back to savedHead across queued ripple trims", () => {
    const base: OverlayTimesBase = {
      headId: head,
      rippleSteps: [
        { kind: "cut", start: 10, end: 15 },
        { kind: "insert", at: 30, duration: 2 },
      ],
    };
    expect(
      overlayCommandAt(
        {
          kind: "add",
          payload: { kind: "lower_third", ref: "host", start: 20, end: 24 },
        },
        base,
      ).payload,
    ).toEqual({
      kind: "lower_third",
      ref: "host",
      start: 25,
      end: 29,
      times_head_id: "then",
    });
    expect(
      overlayCommandAt(
        { kind: "move", payload: { overlay_id: "ov", start: 35 } },
        base,
        { start: 35, end: 39 },
      ).payload,
    ).toEqual({
      overlay_id: "ov",
      start: 38,
      times_head_id: "then",
    });
    expect(
      overlayCommandAt(
        { kind: "trim", payload: { overlay_id: "ov", end: 39 } },
        base,
        { start: 35, end: 39 },
      ).payload,
    ).toEqual({
      overlay_id: "ov",
      end: 42,
      times_head_id: "then",
    });
    expect(
      overlayCommandAt(
        { kind: "update", payload: { overlay_id: "ov", start: 34, end: 40 } },
        base,
      ).payload,
    ).toEqual({
      overlay_id: "ov",
      start: 37,
      end: 43,
      times_head_id: "then",
    });
  });

  it("omits times_head_id when an overlay sits inside newly extended audio", () => {
    const base: OverlayTimesBase = {
      headId: head,
      rippleSteps: [{ kind: "insert", at: 15, duration: 5 }],
    };
    expect(
      overlayCommandAt(
        {
          kind: "add",
          payload: { kind: "lower_third", ref: "host", start: 16, end: 19 },
        },
        base,
      ).payload,
    ).toEqual({
      kind: "lower_third",
      ref: "host",
      start: 16,
      end: 19,
    });
  });

  it("rejects partial insert overlaps, keeps spanning adds, and guards trim bounds", () => {
    const base: OverlayTimesBase = {
      headId: head,
      rippleSteps: [{ kind: "insert", at: 15, duration: 5 }],
    };
    expect(
      overlayCommandAt(
        {
          kind: "add",
          payload: { kind: "lower_third", ref: "host", start: 12, end: 18 },
        },
        base,
      ).payload,
    ).toEqual({
      kind: "lower_third",
      ref: "host",
      start: 12,
      end: 18,
    });
    expect(
      overlayCommandAt(
        {
          kind: "add",
          payload: { kind: "lower_third", ref: "host", start: 17, end: 23 },
        },
        base,
      ).payload,
    ).toEqual({
      kind: "lower_third",
      ref: "host",
      start: 17,
      end: 23,
    });
    expect(
      overlayCommandAt(
        {
          kind: "add",
          payload: { kind: "lower_third", ref: "host", start: 10, end: 25 },
        },
        base,
      ).payload,
    ).toEqual({
      kind: "lower_third",
      ref: "host",
      start: 10,
      end: 20,
      times_head_id: "then",
    });
    expect(
      overlayCommandAt(
        { kind: "trim", payload: { overlay_id: "ov", end: 20 } },
        base,
        { start: 10, end: 20 },
      ).payload,
    ).toEqual({
      overlay_id: "ov",
      end: 20,
    });
    expect(
      overlayCommandAt(
        { kind: "trim", payload: { overlay_id: "ov", end: 21 } },
        base,
        { start: 10, end: 21 },
      ).payload,
    ).toEqual({
      overlay_id: "ov",
      end: 16,
      times_head_id: "then",
    });
    expect(
      overlayCommandAt(
        { kind: "trim", payload: { overlay_id: "ov", start: 15 } },
        base,
        { start: 15, end: 25 },
      ).payload,
    ).toEqual({
      overlay_id: "ov",
      start: 15,
    });
    expect(
      overlayCommandAt(
        { kind: "trim", payload: { overlay_id: "ov", start: 20 } },
        base,
        { start: 20, end: 25 },
      ).payload,
    ).toEqual({
      overlay_id: "ov",
      start: 15,
      times_head_id: "then",
    });
  });

  it("omits times_head_id when MoveOverlay straddles a queued cut or insert seam or fails a chained span", () => {
    const cutBase: OverlayTimesBase = {
      headId: head,
      rippleSteps: [{ kind: "cut", start: 10, end: 15 }],
    };
    expect(
      overlayCommandAt(
        { kind: "move", payload: { overlay_id: "ov", start: 8 } },
        cutBase,
        { start: 8, end: 11, originStart: 20, originEnd: 23 },
      ).payload,
    ).toEqual({ overlay_id: "ov", start: 8 });
    expect(
      overlayCommandAt(
        { kind: "move", payload: { overlay_id: "ov", start: 20 } },
        cutBase,
        { start: 20, end: 23, originStart: 8, originEnd: 11 },
      ).payload,
    ).toEqual({ overlay_id: "ov", start: 20 });

    const insertBase: OverlayTimesBase = {
      headId: head,
      rippleSteps: [{ kind: "insert", at: 15, duration: 5 }],
    };
    expect(
      overlayCommandAt(
        { kind: "move", payload: { overlay_id: "ov", start: 14 } },
        insertBase,
        { start: 14, end: 21, originStart: 22, originEnd: 29 },
      ).payload,
    ).toEqual({ overlay_id: "ov", start: 14 });

    const chainBase: OverlayTimesBase = {
      headId: head,
      rippleSteps: [
        { kind: "insert", at: 15, duration: 5 },
        { kind: "cut", start: 25, end: 30 },
      ],
    };
    expect(
      overlayCommandAt(
        { kind: "trim", payload: { overlay_id: "ov", end: 23 } },
        chainBase,
        { start: 17, end: 23 },
      ).payload,
    ).toEqual({ overlay_id: "ov", end: 23 });
  });
});
