import { readFileSync } from "node:fs";
import Ajv2020 from "ajv/dist/2020.js";
import { describe, expect, it } from "vitest";
import {
  programCamera,
  programShot,
  programView,
} from "../test/programFixtures";
import {
  activeShotAt,
  anglePayload,
  nonEmpty,
  pinPayload,
  resolvePick,
  shownCameraAt,
} from "./programPayloads";
import {
  applyProgramSwitchIntent,
  closeLivePinAt,
  createProgramSwitchState,
  markShotsReviewed,
  type ProgramSend,
  type ProgramSwitchState,
} from "./programSwitchState";
import { PROGRAM_MODES } from "./videoProgramViewModel";

const root = `${process.cwd()}/../..`;
const schema = JSON.parse(
  readFileSync(`${root}/schemas/document-commands.schema.json`, "utf8"),
);
const golden = JSON.parse(
  readFileSync(`${root}/tests/fixtures/video_program_payloads.json`, "utf8"),
) as {
  accepts: Record<string, unknown[]>;
  rejects: Record<string, unknown[]>;
};

const ajv = new Ajv2020({ allErrors: true, strict: true });
ajv.addKeyword("discriminator");
ajv.addSchema(schema);
const validator = (name: string) => {
  const found = ajv.getSchema(`${schema.$id}#/$defs/${name}Payload`);
  if (!found) throw new Error(`missing ${name}Payload`);
  return found;
};

const PROGRAM = programView({
  cameras: [
    programCamera("camA", { wide: true }),
    programCamera("camB"),
    programCamera("camC", { synced: false }),
    programCamera("camD"),
  ],
  shots: [programShot("s1", 0, 10, "camB"), programShot("s2", 10, 20, "camA")],
});
const digit = (i: number) =>
  ({ kind: "pin_camera", cameraIndex: i, digit: i + 1 }) as const;

function produced(): Record<string, unknown[]> {
  const sends: ProgramSend[] = [];
  const keep = (send: ProgramSend | null) => {
    if (send) sends.push(send);
  };
  const playing = createProgramSwitchState({ hasVideo: true, isPlaying: true });
  const opened = applyProgramSwitchIntent({
    state: playing,
    intent: digit(1),
    playheadSec: 10,
    program: PROGRAM,
  });
  const chained = applyProgramSwitchIntent({
    state: opened.state,
    intent: { kind: "pin_wide" },
    playheadSec: 14.5,
    program: PROGRAM,
  });
  keep(chained.send);
  const press = (state: ProgramSwitchState, playheadSec: number) =>
    applyProgramSwitchIntent({
      state,
      intent: { kind: "pin_grid" },
      playheadSec,
      program: PROGRAM,
    });
  const grid = press(press(chained.state, 14.5).state, 14.5);
  keep(closeLivePinAt(grid.state, 22).send);
  const paused = createProgramSwitchState({ hasVideo: true, isPlaying: false });
  keep(
    applyProgramSwitchIntent({
      state: paused,
      intent: digit(1),
      playheadSec: 5,
      program: PROGRAM,
    }).send,
  );
  keep(press(press(paused, 15).state, 15).send);
  const shots = [
    programShot("s1", 0, 4, "camA", { source: "pinned" }),
    programShot("s2", 4, 9, "camA", { reviewed: true }),
    programShot("s3", 9, 15, "camB"),
    programShot("s4", 15, 20, "camA"),
  ];
  return {
    PinShot: sends.flatMap((s) => (s.kind === "pin" ? [s.payload] : [])),
    SetShotAngle: [
      anglePayload("s1", { cam: "camB", also: [] }),
      anglePayload("s2", { cam: "camA", also: ["camB", "camD"] }),
    ],
    MarkShotsReviewed: [markShotsReviewed(shots)],
    UnpinShots: [{ shot_ids: ["s1"] }],
    SetProgramMode: PROGRAM_MODES.map((mode) => ({ mode })),
  };
}

describe("shownCameraAt", () => {
  const cameras = [
    programCamera("late", { synced: false }),
    programCamera("host"),
    programCamera("guest"),
    programCamera("room", { wide: true }),
  ];
  const shots = [
    programShot("b", 20, 30, "host"),
    programShot("a", 5, 10, "guest"),
    programShot("c", 12, 14, "late"),
  ];

  it("follows the host's order where no shot covers the time", () => {
    const program = { cameras, shots };
    expect(shownCameraAt(program, 7)).toBe("guest");
    expect(shownCameraAt(program, 2)).toBe("guest");
    expect(shownCameraAt(program, 11)).toBe("host");
    expect(shownCameraAt(program, 40)).toBe("room");
    expect(shownCameraAt({ cameras: cameras.slice(0, 3), shots }, 40)).toBe(
      "host",
    );
    expect(shownCameraAt({ cameras: [], shots: [] }, 0)).toBeNull();
  });
});

describe("program payloads", () => {
  it("every payload the pure modules produce equals the golden accepts and validates", () => {
    for (const [command, payloads] of Object.entries(produced())) {
      expect(payloads.length).toBeGreaterThan(0);
      for (const payload of payloads) {
        expect(golden.accepts[command]).toContainEqual(payload);
        expect(validator(command)(payload), command).toBe(true);
      }
    }
  });

  it("the schema accepts every golden accept", () => {
    for (const [command, payloads] of Object.entries(golden.accepts))
      for (const payload of payloads)
        expect(validator(command)(payload), command).toBe(true);
  });

  it("the schema refuses the shapes it can express", () => {
    const refused: [string, unknown][] = [
      ["SetProgramMode", { mode: "assisted" }],
      ["SetProgramMode", { mode: "auto", extra: 1 }],
      ["MarkShotsReviewed", { shot_ids: [] }],
      ["PinShot", { cam: "camA", start: 0, end: 3, extra: true }],
      ["SetShotAngle", { shot_id: null, cam: "camA" }],
    ];
    for (const [command, payload] of refused)
      expect(validator(command)(payload), command).toBe(false);
  });

  it("review ids are explicit, no ids means every unreviewed shot, and an empty selection sends nothing", () => {
    expect(nonEmpty([])).toBeNull();
    expect(nonEmpty(["a", "b"])).toEqual(["a", "b"]);
    expect(markShotsReviewed([programShot("s1", 0, 1, "camA")], [])).toBeNull();
  });

  it("resolves picks in camera order and omits an empty also", () => {
    expect(activeShotAt(PROGRAM.shots, 10)?.id).toBe("s2");
    expect(activeShotAt(PROGRAM.shots, 20)).toBeNull();
    expect(resolvePick(PROGRAM.cameras, { kind: "wide" }, null)).toEqual({
      cam: "camA",
      also: [],
    });
    expect(resolvePick(PROGRAM.cameras, { kind: "grid", size: 4 }, null)).toBe(
      "too_few_cameras",
    );
    expect(pinPayload({ cam: "camA", also: [] }, 3)).toEqual({
      cam: "camA",
      start: 3,
    });
    expect(pinPayload({ cam: "camA", also: [] }, 0, 1)).toEqual({
      cam: "camA",
      start: 0,
      end: 1,
    });
    expect(anglePayload("s1", { cam: "camA", also: ["camB"] })).toEqual({
      shot_id: "s1",
      cam: "camA",
      also: ["camB"],
    });
  });
});
