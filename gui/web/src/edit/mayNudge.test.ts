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
});
