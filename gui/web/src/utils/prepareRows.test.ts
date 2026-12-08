import { describe, expect, it } from "vitest";
import { ownerRow, ROW_ORDER, ROW_STEPS, stepActivity } from "./prepareRows";

describe("prepareRows", () => {
  it("gives every listed step exactly one owning row", () => {
    const all = ROW_ORDER.flatMap((row) => ROW_STEPS[row]);
    expect(new Set(all).size).toBe(all.length);
    expect(ownerRow("clean_audio")).toBe("clean");
    expect(ownerRow("align_tracks")).toBe("align");
    expect(ownerRow("export_deliverables")).toBeUndefined();
  });

  it("names the activity of the row a step runs in", () => {
    expect(stepActivity("clean_audio")).toBe("Cleaning");
    expect(stepActivity("ingest_tracks")).toBeUndefined();
    expect(stepActivity("mix_music")).toBeUndefined();
  });

  it("uses the run window row for steps that run ahead of their owner", () => {
    expect(ownerRow("extract_room_tone_beds")).toBe("clean");
    expect(stepActivity("extract_room_tone_beds")).toBe("Lining up tracks");
    expect(ownerRow("fill_gate_holes")).toBe("clean");
    expect(stepActivity("fill_gate_holes")).toBe("Lining up tracks");
  });

  it.each(["extract_room_tone_beds", "fill_gate_holes"])(
    "uses the owning activity for %s only when both alignment operations were skipped",
    (step) => {
      for (const skipped of [
        undefined,
        [],
        ["align_tracks"],
        ["require_align_accept"],
        ["other_step"],
      ]) {
        expect(stepActivity(step, skipped)).toBe("Lining up tracks");
      }
      expect(stepActivity(step, ["align_tracks", "require_align_accept"])).toBe(
        "Cleaning",
      );
    },
  );
});
