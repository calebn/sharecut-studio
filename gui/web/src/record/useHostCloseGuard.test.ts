import { act, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import {
  _resetPageCloseRiskForTests,
  desktopCloseGuardArmed,
} from "../desktop/useDesktopCloseGuard";
import { recordSnapshot } from "../test/fixtures";
import { useRecordHostStore } from "./hostStore";
import { createHostVideoWriter } from "./hostVideoWriter";
import type { RecordSnapshot } from "./types";
import { useHostCloseGuard } from "./useHostCloseGuard";

const leaves = () =>
  window.dispatchEvent(new Event("beforeunload", { cancelable: true }));

const guard = (snapshot: RecordSnapshot | null) =>
  renderHook(
    (at: RecordSnapshot | null) =>
      useHostCloseGuard({
        recordingLocally: false,
        finalizing: false,
        snapshot: at,
      }),
    { initialProps: snapshot },
  );

describe("useHostCloseGuard", () => {
  afterEach(() => {
    _resetPageCloseRiskForTests();
    useRecordHostStore.setState(useRecordHostStore.getInitialState(), true);
  });

  it("holds the page and the app after Stop and after End room while video is in memory", () => {
    const writer = createHostVideoWriter({
      open: () => new Promise(() => undefined),
      append: () => new Promise(() => undefined),
      finish: () => new Promise(() => undefined),
      status: () => new Promise(() => undefined),
    });
    const { setHostVideoUnsaved, markEnded } = useRecordHostStore.getState();
    const room = recordSnapshot({ session_id: "rec-1", state: "stopped" });
    useRecordHostStore.setState({ snapshot: room });
    const { rerender } = guard(room);
    expect([leaves(), desktopCloseGuardArmed()]).toEqual([true, false]);

    act(() => setHostVideoUnsaved(writer, true));
    expect([leaves(), desktopCloseGuardArmed()]).toEqual([false, true]);
    act(() => markEnded("rec-1"));
    rerender(null);
    expect([leaves(), desktopCloseGuardArmed()]).toEqual([false, true]);
    act(() => setHostVideoUnsaved(writer, false));
    expect([leaves(), desktopCloseGuardArmed()]).toEqual([true, false]);
  });

  it("keeps the app's guard while it can't tell whether a room is open", () => {
    const { rerender } = guard(recordSnapshot({ state: "recording" }));
    rerender(null);
    expect(desktopCloseGuardArmed()).toBe(true);
    rerender(recordSnapshot({ state: "stopped" }));
    expect(desktopCloseGuardArmed()).toBe(false);
    rerender(recordSnapshot({ state: "recording" }));
    rerender(null);
    act(() => useRecordHostStore.getState().setConnected(true));
    expect(desktopCloseGuardArmed()).toBe(true);
    // The server says that there is no room: it was ended elsewhere.
    act(() => useRecordHostStore.getState().settleRecord());
    expect(desktopCloseGuardArmed()).toBe(false);
  });
});
