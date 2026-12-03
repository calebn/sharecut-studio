import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useDawStore } from "../state/dawStore";
import {
  reconcileOnly,
  seedScript,
  transcribeRun,
} from "../test/scriptHostKit";
import {
  NOTICE_SETTLE_MS,
  useTranscriptStaleNotice,
} from "./useTranscriptStaleNotice";

const settle = (ms: number) =>
  act(() => {
    vi.advanceTimersByTime(ms);
  });

function show(
  reconciliation: Record<string, unknown> = {},
  renderStatus: Record<string, unknown> = {},
) {
  act(() => {
    useDawStore.setState({
      project: {
        ...useDawStore.getState().project,
        ...reconcileOnly(reconciliation, renderStatus),
      } as never,
    });
  });
}

describe("useTranscriptStaleNotice", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    useDawStore.setState({ activityJob: null, renderPreviewBusy: false });
    seedScript({ project: reconcileOnly() });
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it("is false at 2.9 s and true at 3 s of a settled stale transcript", () => {
    const { result } = renderHook(() => useTranscriptStaleNotice());
    expect(result.current).toBe(false);
    settle(NOTICE_SETTLE_MS - 100);
    expect(result.current).toBe(false);
    settle(100);
    expect(result.current).toBe(true);
  });

  it("is false while a reconcile is pending, then shows 3 s after it ends", () => {
    seedScript({ project: reconcileOnly({ pending: true }) });
    const { result } = renderHook(() => useTranscriptStaleNotice());
    settle(NOTICE_SETTLE_MS * 2);
    expect(result.current).toBe(false);
    show({ pending: false });
    settle(NOTICE_SETTLE_MS - 100);
    expect(result.current).toBe(false);
    settle(100);
    expect(result.current).toBe(true);
  });

  it("is false when policy turns the reconcile off", () => {
    seedScript({ project: reconcileOnly({ auto: false }) });
    const { result } = renderHook(() => useTranscriptStaleNotice());
    settle(NOTICE_SETTLE_MS * 2);
    expect(result.current).toBe(false);
  });

  it("is false when the transcript is fresh, and leaves at once when it becomes fresh", () => {
    const { result } = renderHook(() => useTranscriptStaleNotice());
    settle(NOTICE_SETTLE_MS);
    expect(result.current).toBe(true);
    show({ stale: false });
    expect(result.current).toBe(false);
  });

  it("is false while the mix is behind", () => {
    seedScript({
      project: reconcileOnly({}, { needs_rerender: true }),
    });
    const { result } = renderHook(() => useTranscriptStaleNotice());
    settle(NOTICE_SETTLE_MS * 2);
    expect(result.current).toBe(false);
  });

  it.each([
    ["a render", { renderPreviewBusy: true }],
    ["a pipeline run", { pipelineJob: transcribeRun() }],
  ])(
    "is false while %s runs, and each start resets the timer",
    (_name, busy) => {
      const { result } = renderHook(() => useTranscriptStaleNotice());
      settle(NOTICE_SETTLE_MS - 100);
      act(() => useDawStore.setState(busy));
      expect(result.current).toBe(false);
      act(() =>
        useDawStore.setState({ renderPreviewBusy: false, pipelineJob: null }),
      );
      settle(NOTICE_SETTLE_MS - 100);
      expect(result.current).toBe(false);
      settle(100);
      expect(result.current).toBe(true);
    },
  );

  it("is false while an activity job runs", () => {
    const { result } = renderHook(() => useTranscriptStaleNotice());
    settle(NOTICE_SETTLE_MS);
    expect(result.current).toBe(true);
    act(() =>
      useDawStore.setState({
        activityJob: transcribeRun({ id: "act-1" }) as never,
      }),
    );
    expect(result.current).toBe(false);
  });

  it("is false with no project", () => {
    useDawStore.setState({ project: null });
    const { result } = renderHook(() => useTranscriptStaleNotice());
    settle(NOTICE_SETTLE_MS * 2);
    expect(result.current).toBe(false);
  });

  it("does not restart the timer when the project object is replaced while stale", () => {
    const { result } = renderHook(() => useTranscriptStaleNotice());
    settle(NOTICE_SETTLE_MS - 1000);
    show();
    settle(500);
    show();
    settle(500);
    expect(result.current).toBe(true);
  });

  it("restarts the timer on an epoch change", () => {
    const { result } = renderHook(() => useTranscriptStaleNotice());
    settle(NOTICE_SETTLE_MS);
    expect(result.current).toBe(true);
    act(() => useDawStore.setState({ projectEpoch: 99 }));
    expect(result.current).toBe(false);
    settle(NOTICE_SETTLE_MS - 100);
    expect(result.current).toBe(false);
    settle(100);
    expect(result.current).toBe(true);
  });

  it("is false for an Editor share link even though it may refresh the mix", () => {
    seedScript({
      projectPath: "share:abc",
      shareCapabilities: ["edit"],
      project: reconcileOnly(),
    });
    const { result } = renderHook(() => useTranscriptStaleNotice());
    settle(NOTICE_SETTLE_MS * 2);
    expect(result.current).toBe(false);
  });

  it("is false in guest mode", () => {
    seedScript({ guestMode: "review", project: reconcileOnly() });
    const { result } = renderHook(() => useTranscriptStaleNotice());
    settle(NOTICE_SETTLE_MS * 2);
    expect(result.current).toBe(false);
  });
});
