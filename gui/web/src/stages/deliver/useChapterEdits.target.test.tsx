import { act, renderHook } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { useChapterEdits } from "./useChapterEdits";
import { useDeliverNotices } from "./useDeliverNotices";

describe("chapter finding focus", () => {
  it("focuses the unique current blank at the exact position without writing", () => {
    const onChapters = vi.fn();
    const { result } = renderHook(() => {
      const notices = useDeliverNotices();
      return useChapterEdits({
        initialChapters: [
          { id: "a", at: 0, title: "First" },
          { id: "b", at: 7.4, title: "  " },
        ],
        onChapters,
        total: 100,
        getPlayheadSec: () => 0,
        notices,
      });
    });
    act(() => expect(result.current.focusUntitledTitleAt(7.4)).toBe(true));
    expect(result.current.chapterFocus).toEqual({
      id: "b",
      part: "title",
      select: true,
    });
    expect(onChapters).not.toHaveBeenCalled();
    act(() => result.current.chapterFocused());
    act(() => expect(result.current.focusUntitledTitleAt(7)).toBe(false));
    expect(result.current.chapterFocus).toBeNull();
    expect(onChapters).not.toHaveBeenCalled();
  });

  it("checks current edited rows rather than the initial snapshot", () => {
    const { result } = renderHook(() => {
      const notices = useDeliverNotices();
      return useChapterEdits({
        initialChapters: [{ id: "a", at: 7.4, title: "" }],
        total: 100,
        getPlayheadSec: () => 0,
        notices,
      });
    });
    act(() => {
      result.current.retitle("a", "Now named");
      expect(result.current.focusUntitledTitleAt(7.4)).toBe(false);
    });
    expect(result.current.chapterFocus).toBeNull();
  });

  it.each([
    { rows: [{ id: "a", at: 0, title: "Named" }], at: 0 },
    {
      rows: [
        { id: "a", at: 0, title: "" },
        { id: "b", at: 0, title: "Named" },
      ],
      at: 0,
    },
    { rows: [{ id: "a", at: 0, title: "" }], at: Number.NaN },
  ])("rejects stale, ambiguous and malformed targets", ({ rows, at }) => {
    const onChapters = vi.fn();
    const { result } = renderHook(() => {
      const notices = useDeliverNotices();
      return useChapterEdits({
        initialChapters: rows,
        onChapters,
        total: 100,
        getPlayheadSec: () => 0,
        notices,
      });
    });
    act(() => expect(result.current.focusUntitledTitleAt(at)).toBe(false));
    expect(result.current.chapterFocus).toBeNull();
    expect(onChapters).not.toHaveBeenCalled();
  });
});
