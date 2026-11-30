import { act, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { rememberFrozenReview } from "../api/project";
import { shareProjectKey } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { minimalProject } from "../test/fixtures";
import { useFrozenReviewSync } from "./useFrozenReviewSync";

const TOKEN = "frozenTok";

function open(path = shareProjectKey(TOKEN)) {
  useDawStore.setState({ frozenReview: false, selection: null });
  return renderHook(({ at }) => useFrozenReviewSync(at), {
    initialProps: { at: path },
  });
}

afterEach(() => {
  rememberFrozenReview(TOKEN, false);
  rememberFrozenReview("secondTok", false);
});

describe("useFrozenReviewSync", () => {
  it("is true when the link's bootstrap said it plays a published copy", () => {
    rememberFrozenReview(TOKEN, true);
    open();
    expect(useDawStore.getState().frozenReview).toBe(true);
  });

  it("is false for a live link", () => {
    open();
    expect(useDawStore.getState().frozenReview).toBe(false);
  });

  it("follows a later bootstrap that turns the link frozen, and clears a range selection", () => {
    open();
    useDawStore.setState({
      selection: {
        kind: "transcriptRange",
        trackId: "a",
        startWordIndex: 1,
        endWordIndex: 2,
      },
    });
    act(() => rememberFrozenReview(TOKEN, true));
    expect(useDawStore.getState().frozenReview).toBe(true);
    expect(useDawStore.getState().selection).toBeNull();
  });

  it("keeps a selection that is not a range when the link turns frozen", () => {
    open();
    useDawStore.setState({ selection: { kind: "track", trackId: "a" } });
    act(() => rememberFrozenReview(TOKEN, true));
    expect(useDawStore.getState().selection).toEqual({
      kind: "track",
      trackId: "a",
    });
  });

  it("ignores another link's bootstrap", () => {
    open();
    act(() => rememberFrozenReview("otherTok", true));
    expect(useDawStore.getState().frozenReview).toBe(false);
    rememberFrozenReview("otherTok", false);
  });

  it("leaves the flag false on the host", () => {
    open("/tmp/ep.project.json");
    expect(useDawStore.getState().frozenReview).toBe(false);
  });

  it("turns false again when a later bootstrap says the link is live", () => {
    rememberFrozenReview(TOKEN, true);
    open();
    act(() => rememberFrozenReview(TOKEN, false));
    expect(useDawStore.getState().frozenReview).toBe(false);
  });

  it("stops following the link once unmounted", () => {
    const view = open();
    view.unmount();
    act(() => rememberFrozenReview(TOKEN, true));
    expect(useDawStore.getState().frozenReview).toBe(false);
  });

  it("reads the new link when the token changes, and drops the old one", () => {
    rememberFrozenReview("secondTok", true);
    const view = open();
    expect(useDawStore.getState().frozenReview).toBe(false);
    view.rerender({ at: shareProjectKey("secondTok") });
    expect(useDawStore.getState().frozenReview).toBe(true);
    act(() => rememberFrozenReview(TOKEN, false));
    act(() => rememberFrozenReview("secondTok", false));
    expect(useDawStore.getState().frozenReview).toBe(false);
    rememberFrozenReview(TOKEN, true);
    expect(useDawStore.getState().frozenReview).toBe(false);
    rememberFrozenReview(TOKEN, false);
  });

  it("goes back to false when the session moves from a frozen link to the host", () => {
    rememberFrozenReview(TOKEN, true);
    const view = open();
    view.rerender({ at: "/tmp/ep.project.json" });
    expect(useDawStore.getState().frozenReview).toBe(false);
  });

  describe("with the flag already written by hydrate", () => {
    const RANGE = {
      kind: "transcriptRange",
      trackId: "a",
      startWordIndex: 1,
      endWordIndex: 2,
    } as const;
    const hydrated = () => {
      useDawStore
        .getState()
        .hydrate(shareProjectKey(TOKEN), minimalProject(), "comment", ["view"]);
      return renderHook(() => useFrozenReviewSync(shareProjectKey(TOKEN)));
    };

    it("keeps the flag true when the sync mounts on a frozen link", () => {
      rememberFrozenReview(TOKEN, true);
      hydrated();
      expect(useDawStore.getState().frozenReview).toBe(true);
    });

    it("still turns false on a later flip to live", () => {
      rememberFrozenReview(TOKEN, true);
      hydrated();
      act(() => rememberFrozenReview(TOKEN, false));
      expect(useDawStore.getState().frozenReview).toBe(false);
    });

    it("still clears a range selection and updates the store on a later flip to frozen", () => {
      hydrated();
      useDawStore.setState({ selection: RANGE });
      act(() => rememberFrozenReview(TOKEN, true));
      expect(useDawStore.getState().frozenReview).toBe(true);
      expect(useDawStore.getState().selection).toBeNull();
    });

    it("clears a range selection on a flip back to frozen after it went live", () => {
      rememberFrozenReview(TOKEN, true);
      hydrated();
      act(() => rememberFrozenReview(TOKEN, false));
      useDawStore.setState({ selection: RANGE });
      act(() => rememberFrozenReview(TOKEN, true));
      expect(useDawStore.getState().frozenReview).toBe(true);
      expect(useDawStore.getState().selection).toBeNull();
    });

    it("clears a range selection when the flag was already written ahead of the flip", () => {
      hydrated();
      useDawStore.setState({ selection: RANGE });
      // hydrate's same-path write lands before the bootstrap's listener fires.
      rememberFrozenReview(TOKEN, true);
      useDawStore.setState({ frozenReview: true, selection: RANGE });
      act(() => {
        rememberFrozenReview(TOKEN, false);
        rememberFrozenReview(TOKEN, true);
      });
      expect(useDawStore.getState().frozenReview).toBe(true);
      expect(useDawStore.getState().selection).toBeNull();
    });

    it("drops the range selection once when the store was written ahead of the flip", () => {
      open();
      useDawStore.setState({ frozenReview: true, selection: RANGE });
      const setSelection = vi.spyOn(useDawStore.getState(), "setSelection");
      act(() => rememberFrozenReview(TOKEN, true));
      expect(setSelection).toHaveBeenCalledTimes(1);
      expect(useDawStore.getState().selection).toBeNull();
      useDawStore.setState({ selection: RANGE });
      act(() => rememberFrozenReview(TOKEN, true));
      expect(setSelection).toHaveBeenCalledTimes(1);
      setSelection.mockRestore();
    });
  });
});
