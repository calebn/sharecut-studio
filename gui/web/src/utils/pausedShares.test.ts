import { act, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { buildCommandContext, evaluateWhen } from "../commands/context";
import { useFrozenReviewSync } from "../hooks/useFrozenReviewSync";
import {
  canApplyPass12,
  canComment,
  canReply,
  canRetimePendingEdit,
  canReviewPendingEdit,
  guestMayRange,
  rangeEditMode,
} from "../shareMode";
import { scriptGuestOf } from "../stage/edit/script/scriptGuest";
import { useDawStore } from "../state/dawStore";
import { minimalProject } from "../test/fixtures";
import { rememberSharingPaused } from "./pausedShares";

const COMMENTER = ["play", "view", "comment", "reply", "action", "suggest"];
const EDITOR = [...COMMENTER, "edit"];
const LINK = "share:tok";
const PAUSED = "The host has paused updates. You can still play and comment.";

afterEach(() => {
  rememberSharingPaused("tok", false);
  useDawStore.setState({
    projectPath: "",
    project: null,
    guestMode: null,
    shareCapabilities: null,
    selection: null,
  });
});

describe.each([
  ["edit", EDITOR],
  ["comment", COMMENTER],
])("a link with %s while the host has paused updates", (mode, held) => {
  it("offers no edit that the server refuses, and still takes comments", () => {
    rememberSharingPaused("tok", true);
    expect(rangeEditMode(LINK, held, false)).toBe("none");
    expect(canApplyPass12(LINK, mode, held)).toBe(false);
    expect(canReviewPendingEdit(LINK, held)).toBe(false);
    expect(canRetimePendingEdit(LINK, held, "me", "me", false)).toBe(false);
    expect(canComment(LINK, mode, held)).toBe(true);
    expect(canReply(LINK, mode, held)).toBe(true);
    expect(guestMayRange(LINK, mode, held, false)).toBe(true);
    expect(scriptGuestOf(LINK, mode, "none", false)).toBe("commenter");
  });

  it("edits again after Resume, and no other link was held", () => {
    rememberSharingPaused("tok", true);
    expect(rangeEditMode("share:other", held, false)).not.toBe("none");
    rememberSharingPaused("tok", false);
    expect(rangeEditMode(LINK, held, false)).not.toBe("none");
  });
});

it("says why, and tells the views as soon as the host pauses", () => {
  useDawStore.setState({
    projectPath: LINK,
    project: minimalProject(),
    guestMode: "edit",
    shareCapabilities: EDITOR,
    selection: {
      kind: "transcriptRange",
      trackId: "a",
      startWordIndex: 1,
      endWordIndex: 2,
    },
  });
  renderHook(() => useFrozenReviewSync(LINK));
  const before = useDawStore.getState().shareCapabilities;
  act(() => rememberSharingPaused("tok", true));
  const state = useDawStore.getState();
  expect(state.shareCapabilities).toEqual(EDITOR);
  expect(state.shareCapabilities).not.toBe(before);
  expect(state.selection).toBeNull();
  for (const when of ["canEditMix", "canEditEnvelopes"] as const)
    expect(evaluateWhen(when, buildCommandContext())).toEqual({
      ok: false,
      reason: PAUSED,
    });
});
