import { describe, expect, it } from "vitest";
import type { QueuedCommand } from "./offlineStore";
import { chainQueuedTextBaseline } from "./queuedTextBaseline";

const queued = (
  type: string,
  payload: Record<string, unknown>,
): QueuedCommand => ({
  command_id: JSON.stringify(payload),
  client_id: "fixture-client",
  client_seq: 1,
  type,
  payload,
  created_at: 0,
});
const intro = (value: string, seen: string | null) =>
  queued("SetFeedField", {
    key: "item.intro",
    value,
    expected: { value: seen },
  });
const names = (fields: Record<string, unknown>, expected: unknown) =>
  queued("SetTrackMeta", { track_id: "host", ...fields, expected });
const expectedOf = (queue: QueuedCommand[], cmd: QueuedCommand) =>
  chainQueuedTextBaseline(queue, cmd).payload.expected;

describe("chainQueuedTextBaseline", () => {
  it("bases an edit from before the queued one on the queued text", () => {
    const first = intro("One", null);
    expect(expectedOf([first], intro("Two", null))).toEqual({ value: "One" });
    const clear = queued("ClearFeedField", {
      key: "item.intro",
      expected: { value: "Old" },
    });
    expect(expectedOf([clear], intro("Two", "Old"))).toEqual({ value: null });
  });

  it("bases an edit made after a reload on the last of several queued ones", () => {
    const edits = [intro("One", null), intro("Two", "One")];
    expect(expectedOf(edits, intro("Three", null))).toEqual({ value: "Two" });
    expect(expectedOf(edits, intro("Three", "One"))).toEqual({ value: "Two" });
    // The second was based on someone else's text, so the first no longer counts.
    const broken = [intro("One", null), intro("Two", "Theirs")];
    expect(expectedOf(broken, intro("Three", null))).toEqual({ value: null });

    const renames = [
      names({ label: "Bo" }, { label: "Ann" }),
      names({ label: "Cy" }, { label: "Bo" }),
    ];
    expect(
      expectedOf(renames, names({ label: "Di" }, { label: "Ann" })),
    ).toEqual({ label: "Cy" });
  });

  it("keeps what an edit saw when that is anything else", () => {
    const first = intro("One", null);
    for (const cmd of [
      intro("Two", "One"),
      intro("Two", "Someone's newer text"),
      queued("SetFeedField", { key: "item.intro", value: "No baseline" }),
      queued("SetFeedField", {
        key: "item.title",
        value: "x",
        expected: { value: null },
      }),
      queued("RenameProject", { name: "x" }),
    ])
      expect(chainQueuedTextBaseline([first], cmd)).toBe(cmd);
  });

  it("chains a track's names, and drops a label that a new speaker may have renamed", () => {
    const seen = { label: "Ann", speaker: "Ann" };
    const both = names({ label: "Bo", speaker: "Bo" }, seen);
    expect(
      expectedOf([both], names({ label: "Cy" }, { label: "Ann" })),
    ).toEqual({ label: "Bo" });
    expect(
      expectedOf([both], names({ label: "Cy" }, { label: "Dr Ann" })),
    ).toEqual({ label: "Dr Ann" });
    const speaker = names({ speaker: "Bo" }, { speaker: "Ann" });
    expect(expectedOf([speaker], names({ label: "Cy" }, seen))).toEqual({
      speaker: "Bo",
    });
  });
});
