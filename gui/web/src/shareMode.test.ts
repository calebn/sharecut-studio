import { describe, expect, it } from "vitest";
import {
  canApplyPass12,
  canApplyStructural,
  canComment,
  canHostMutate,
  canRefreshMix,
  canReply,
  canRetimePendingEdit,
  canReviewPendingEdit,
  canSetAction,
  canSuggestStructural,
  commentRole,
  guestHearsMixOnly,
  hasShareCapability,
  isShareProjectKey,
  rangeEditMode,
  readsTranscriptWords,
  shareProjectKey,
  shareTokenFromKey,
} from "./shareMode";
import { COMMENTER_CAPABILITIES } from "./test/fixtures";

const editCaps = [...COMMENTER_CAPABILITIES, "edit"];
const suggestCaps = COMMENTER_CAPABILITIES;
const commentCaps = ["play", "comment", "reply"];

describe("shareMode", () => {
  it("round-trips share keys", () => {
    const key = shareProjectKey("abcToken");
    expect(isShareProjectKey(key)).toBe(true);
    expect(shareTokenFromKey(key)).toBe("abcToken");
    expect(isShareProjectKey("/tmp/episode.sharecut")).toBe(false);
  });

  it("mirrors view→play and comment→reply aliases", () => {
    expect(hasShareCapability(["view"], "play")).toBe(true);
    expect(hasShareCapability(["comment"], "reply")).toBe(true);
    expect(hasShareCapability(["play"], "view")).toBe(false);
  });

  it("gates Pass 1–2 apply and suggest by capabilities, not guestMode alone", () => {
    const host = "/tmp/ep.project.json";
    const share = shareProjectKey("tok");
    expect(canApplyPass12(host, null)).toBe(true);
    expect(canHostMutate(host)).toBe(true);

    expect(canApplyPass12(share, "edit")).toBe(false);
    expect(canApplyPass12(share, "edit", editCaps)).toBe(true);
    expect(canApplyPass12(share, "comment", suggestCaps)).toBe(false);
    expect(canApplyPass12(share, "view", ["play", "view"])).toBe(false);
    expect(canHostMutate(share)).toBe(false);
  });

  it("lets suggest guests retime only their own share's suggestions", () => {
    const host = "/tmp/ep.project.json";
    const share = shareProjectKey("tok");
    const mine = "share:aaaaaaaaaaaa";
    const theirs = "share:bbbbbbbbbbbb";
    const authors = [mine, theirs, null, undefined];
    expect(
      authors.map((a) => canRetimePendingEdit(host, null, null, a, false)),
    ).toEqual([true, true, true, true]);
    expect(
      authors.map((a) => canRetimePendingEdit(share, editCaps, mine, a, false)),
    ).toEqual([true, true, true, true]);
    expect(
      authors.map((a) =>
        canRetimePendingEdit(share, suggestCaps, mine, a, false),
      ),
    ).toEqual([true, false, false, false]);
    expect(
      authors.map((a) =>
        canRetimePendingEdit(share, suggestCaps, null, a, false),
      ),
    ).toEqual([false, false, false, false]);
    expect(
      authors.map((a) =>
        canRetimePendingEdit(share, ["play", "view"], mine, a, false),
      ),
    ).toEqual([false, false, false, false]);
  });

  it("lets a Commenter on a published copy retime nothing, its own suggestion included", () => {
    const share = shareProjectKey("tok");
    const mine = "share:aaaaaaaaaaaa";
    expect(canRetimePendingEdit(share, suggestCaps, mine, mine, false)).toBe(
      true,
    );
    expect(canRetimePendingEdit(share, suggestCaps, mine, mine, true)).toBe(
      false,
    );
  });

  it("lets the host and edit guests review every pending edit", () => {
    const share = shareProjectKey("tok");
    expect(canReviewPendingEdit("/tmp/ep.project.json", null)).toBe(true);
    expect(canReviewPendingEdit(share, editCaps)).toBe(true);
    expect(canReviewPendingEdit(share, suggestCaps)).toBe(false);
    expect(canReviewPendingEdit(share, ["play", "view"])).toBe(false);
  });

  it("gates structural apply vs suggest", () => {
    const host = "/tmp/ep.project.json";
    const share = shareProjectKey("tok");
    expect(canApplyStructural(host, null)).toBe(true);
    expect(canSuggestStructural(host, null)).toBe(true);
    expect(canApplyStructural(share, "edit", editCaps)).toBe(true);
    expect(canSuggestStructural(share, "edit", editCaps)).toBe(true);
    expect(canApplyStructural(share, "comment", suggestCaps)).toBe(false);
    expect(canSuggestStructural(share, "comment", suggestCaps)).toBe(true);
    expect(canSuggestStructural(share, "view", ["play", "view"])).toBe(false);
  });

  it("treats any share guestMode as Mix-only", () => {
    expect(guestHearsMixOnly(null)).toBe(false);
    expect(guestHearsMixOnly("view")).toBe(true);
    expect(guestHearsMixOnly("edit")).toBe(true);
    expect(guestHearsMixOnly("comment")).toBe(true);
  });

  it("gates refresh mix to host or Docs Editor", () => {
    const host = "/tmp/ep.project.json";
    const share = shareProjectKey("tok");
    expect(canRefreshMix(host, null)).toBe(true);
    expect(canRefreshMix(share, "edit", editCaps)).toBe(true);
    expect(canRefreshMix(share, "comment", suggestCaps)).toBe(false);
    expect(canRefreshMix(share, "view", ["play", "view"])).toBe(false);
    expect(canRefreshMix(share, "comment", commentCaps)).toBe(false);
  });

  it("does not enable comment from guestMode when caps are omitted", () => {
    const host = "/tmp/ep.project.json";
    const share = shareProjectKey("tok");
    expect(canComment(host, null)).toBe(true);
    expect(canComment(share, "edit")).toBe(false);
    expect(canComment(share, "comment")).toBe(false);
    expect(canComment(share, "view", ["play", "view"])).toBe(false);
    expect(canComment(share, "comment", COMMENTER_CAPABILITIES)).toBe(true);
    expect(canComment(share, "comment", ["play", "reply"])).toBe(false);
    expect(canReply(share, "comment", ["play", "reply"])).toBe(true);
    expect(canReply(share, "comment", ["play", "view", "comment"])).toBe(true);
    expect(canSetAction(share, ["play", "comment", "action"])).toBe(true);
    expect(canSetAction(share, ["play", "comment"])).toBe(false);
    expect(canSetAction(share)).toBe(false);
  });
});

describe("commentRole", () => {
  it("names host or guest from the project path, guest mode and share flag", () => {
    expect(commentRole("/tmp/ep.json", null)).toBe("host");
    expect(commentRole(shareProjectKey("tok"), null)).toBe("guest");
    expect(commentRole("/tmp/ep.json", "comment")).toBe("guest");
    expect(commentRole("/tmp/ep.json", null, true)).toBe("guest");
  });
});

describe("readsTranscriptWords", () => {
  it("lets the host read and a share read only when the bootstrap said so", () => {
    expect(readsTranscriptWords("/p/ep.json", false)).toBe(true);
    expect(readsTranscriptWords("share:abc", false)).toBe(false);
    expect(readsTranscriptWords("share:abc", true)).toBe(true);
  });
});

describe("rangeEditMode on a frozen link", () => {
  const share = shareProjectKey("tok");
  const viewerCaps = ["view", "play"];
  const commenterCaps = ["view", "play", "comment", "suggest", "reply"];
  const editorCaps = [...commenterCaps, "edit"];

  it.each([
    ["host", "/tmp/ep.project.json", null, "edit"],
    ["editor", share, editorCaps, "edit"],
    ["live commenter", share, commenterCaps, "suggest"],
    ["viewer", share, viewerCaps, "none"],
  ] as const)("leaves a live %s link as it was", (_, path, caps, mode) => {
    expect(rangeEditMode(path, caps ? [...caps] : null, false)).toBe(mode);
  });

  it("gives a frozen Commenter no range edit", () => {
    expect(rangeEditMode(share, commenterCaps, true)).toBe("none");
  });

  it("gives a frozen Viewer none too", () => {
    expect(rangeEditMode(share, viewerCaps, true)).toBe("none");
  });
});
