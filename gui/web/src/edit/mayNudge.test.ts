import { describe, expect, it } from "vitest";
import { shareProjectKey } from "../shareMode";
import { COMMENTER_CAPABILITIES, minimalProject } from "../test/fixtures";
import type { PendingEditView } from "../types/project";
import { mayNudge } from "./mayNudge";

const mine = "share:aaaaaaaaaaaa";
const edit = { id: "ed1", author: mine } as PendingEditView;
const project = minimalProject({ pending_edits: [edit] });
const access = (frozenReview: boolean) => ({
  projectPath: shareProjectKey("tok"),
  guestMode: "comment",
  shareCapabilities: COMMENTER_CAPABILITIES,
  shareAuthor: mine,
  frozenReview,
  joinMutationInFlight: false,
});

describe("mayNudge on a pending suggestion", () => {
  it("lets a Commenter nudge its own suggestion on a live link", () => {
    expect(
      mayNudge(access(false), project, {
        kind: "pending",
        editId: "ed1",
      } as never),
    ).toBe(true);
  });

  it("lets a Commenter nudge nothing on a published copy", () => {
    expect(
      mayNudge(access(true), project, {
        kind: "pending",
        editId: "ed1",
      } as never),
    ).toBe(false);
  });

  it.each([
    ["add_chapter", { type: "add_chapter", timebase: "timeline" }],
    ["apply_ducking", { type: "apply_ducking", timebase: "timeline" }],
    ["set_envelope", { type: "set_envelope", timebase: "timeline" }],
    ["split", { type: "split", timebase: "timeline" }],
    ["timeline timebase", { type: "remove", timebase: "timeline" }],
    [
      "exact_range",
      { type: "remove", exact_range: { kind: "exact_range", intervals: [] } },
    ],
  ])("refuses to nudge %s", (_label, patch) => {
    const blocked = minimalProject({
      pending_edits: [{ ...edit, ...patch } as PendingEditView],
    });
    expect(
      mayNudge(access(false), blocked, {
        kind: "pending",
        editId: "ed1",
      } as never),
    ).toBe(false);
  });
});
