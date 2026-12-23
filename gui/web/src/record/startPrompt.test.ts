import { describe, expect, it } from "vitest";
import { recordSnapshot } from "../test/fixtures";
import {
  COUNTDOWN_ENDED_REASON,
  refusedAtCountdownCopy,
  startPromptFor,
  uncoveredPendingIds,
} from "./startPrompt";
import type { RecordSnapshot, StartBlocker } from "./types";

type Pending = Extract<StartBlocker, { code: "consent_pending" }>;

const pending = (id: string, name: string): Pending => ({
  code: "consent_pending",
  participant_id: id,
  display_name: name,
});

const room = (
  rows: StartBlocker[],
  extra: Partial<RecordSnapshot> = {},
): RecordSnapshot => recordSnapshot({ start_blockers: rows, ...extra });

describe("startPromptFor", () => {
  it.each([
    [
      [pending("p_1", "Ben")],
      "Ben hasn't joined and won't be recorded.",
      "Start without Ben",
    ],
    [
      [pending("p_1", "Ben"), pending("p_2", "Cy")],
      "Ben and Cy haven't joined and won't be recorded.",
      "Start without Ben and Cy",
    ],
    [
      [pending("p_1", "Ben"), pending("p_2", "Cy"), pending("p_3", "Dee")],
      "Ben, Cy and Dee haven't joined and won't be recorded.",
      "Start without them",
    ],
    [
      [pending("p_1", "")],
      "A guest hasn't joined and won't be recorded.",
      "Start without them",
    ],
    [
      [pending("p_1", "Guest")],
      "A guest hasn't joined and won't be recorded.",
      "Start without them",
    ],
    [
      [pending("p_1", "Guest (2)"), pending("p_2", "")],
      "2 guests haven't joined and won't be recorded.",
      "Start without them",
    ],
    [
      [pending("p_1", "Ben"), pending("p_2", "")],
      "Ben and a guest haven't joined and won't be recorded.",
      "Start without them",
    ],
    [
      [pending("p_1", ""), pending("p_2", "Guest")],
      "2 guests haven't joined and won't be recorded.",
      "Start without them",
    ],
  ] as [Pending[], string, string][])("words %j", (rows, text, actionLabel) => {
    const prompt = startPromptFor(room(rows));
    expect(prompt?.text).toBe(text);
    expect(prompt?.actionLabel).toBe(actionLabel);
    expect(prompt?.ids).toEqual(rows.map((row) => row.participant_id));
  });

  it("says rejoined only when everyone listed took part in an earlier take", () => {
    const takes = [
      {
        take_index: 0,
        consented_participant_ids: ["p_1"],
        consent_windows: { p_2: [{ start_wall_ms: 1, end_wall_ms: 2 }] },
      },
    ] as unknown as RecordSnapshot["takes"];
    expect(startPromptFor(room([pending("p_1", "Ava")], { takes }))?.text).toBe(
      "Ava hasn't rejoined and won't be recorded.",
    );
    expect(
      startPromptFor(room([pending("p_1", "Ava")], { takes }))?.actionLabel,
    ).toBe("Start without Ava");
    expect(startPromptFor(room([pending("p_2", "Cy")], { takes }))?.text).toBe(
      "Cy hasn't rejoined and won't be recorded.",
    );
    expect(
      startPromptFor(
        room([pending("p_1", "Ava"), pending("p_3", "Ben")], { takes }),
      )?.text,
    ).toBe("Ava and Ben haven't joined and won't be recorded.");
  });

  it("asks nothing when nobody is pending or the room has no recorder", () => {
    expect(startPromptFor(room([]))).toBeNull();
    expect(
      startPromptFor(room([{ code: "no_recorder" }, pending("p_1", "Ben")])),
    ).toBeNull();
  });
});

describe("uncoveredPendingIds", () => {
  it("leaves out only the people named", () => {
    const snap = room([pending("p_1", "Ben"), pending("p_2", "Cy")]);
    expect(uncoveredPendingIds(snap, ["p_1"])).toEqual(["p_2"]);
    expect(uncoveredPendingIds(snap)).toEqual(["p_1", "p_2"]);
  });
});

describe("refusedAtCountdownCopy", () => {
  const counted = (ids: string[]) => ({
    round: 1,
    requested_wall_ms: 1,
    duration_ms: 3000,
    participant_ids: ids,
  });

  it("names someone counted in who needs to join again", () => {
    const snap = room([pending("p_1", "Ava")], {
      pre_roll: counted(["p_host", "p_1"]),
    });
    expect(refusedAtCountdownCopy(snap)).toBe(
      "Ava needs to join again, so the take didn't start.",
    );
  });

  it("ignores someone who was not counted in", () => {
    const snap = room([pending("p_2", "Cy")], {
      pre_roll: counted(["p_host"]),
    });
    expect(refusedAtCountdownCopy(snap)).toBe(COUNTDOWN_ENDED_REASON);
  });

  it("falls back to the plain line with nobody to name", () => {
    expect(refusedAtCountdownCopy(room([]))).toBe(COUNTDOWN_ENDED_REASON);
  });
});
