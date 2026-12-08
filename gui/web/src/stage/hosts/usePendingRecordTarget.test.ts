import { act, renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { replaceTargetOf, sourceMapOf } from "../../edit/pickupTarget";
import type { RecordSnapshot } from "../../record";
import { useDawStore } from "../../state/dawStore";
import { clipRow, minimalProject } from "../../test/fixtures";
import { usePendingRecordTarget } from "./usePendingRecordTarget";

const TRACK = "t1";

function loadProject(sourceStart: number) {
  const project = minimalProject({
    timeline_duration_sec: 100,
    clips: {
      clip_count: 1,
      tracks: {
        [TRACK]: [
          clipRow({
            id: "a",
            track_id: TRACK,
            source_id: "src",
            source_start: sourceStart,
            source_end: sourceStart + 100,
            timeline_start: 0,
            timeline_end: 100,
          }),
        ],
      },
    },
  });
  useDawStore.getState().hydrate("/tmp/p.json", project);
  return project;
}

const snapshot = (over: Partial<RecordSnapshot> = {}): RecordSnapshot =>
  ({
    session_id: "s1",
    state: "lobby",
    take_index: 0,
    participants: [],
    caps: { recorded: 4, producers: 2 },
    takes: [],
    ...over,
  }) as RecordSnapshot;

function room(over: Partial<RecordSnapshot> = {}) {
  const snap = snapshot(over);
  return {
    snapshot: snap,
    state: snap.state,
    lookup: "found" as const,
    controlled: true,
    busy: false,
  };
}

describe("usePendingRecordTarget", () => {
  beforeEach(() => {
    useDawStore.setState({
      pendingRecordTarget: null,
      recordScript: null,
      statusAnnouncement: "",
    });
  });

  it("sends an unchanged target without the client-only fields", () => {
    const project = loadProject(0);
    const send = vi.fn();
    useDawStore.getState().setPendingRecordTarget({
      ...replaceTargetOf({ start: 20, end: 30, trackIds: [TRACK] }, "…a line…"),
      source_map: sourceMapOf(project, 20, 30, [TRACK]),
    });
    renderHook(() => usePendingRecordTarget(room(), send));
    expect(send).toHaveBeenCalledWith({
      kind: "replace",
      from_sec: 20,
      to_sec: 30,
      track_ids: [TRACK],
    });
    expect(useDawStore.getState().recordScript?.text).toBe("…a line…");
    expect(useDawStore.getState().pendingRecordTarget).toBeNull();
  });

  it("sends nothing and says so when the words moved, even with an open lobby", () => {
    const project = loadProject(0);
    const send = vi.fn();
    useDawStore.getState().setPendingRecordTarget({
      ...replaceTargetOf({ start: 20, end: 30, trackIds: [TRACK] }, "…a line…"),
      source_map: sourceMapOf(project, 20, 30, [TRACK]),
    });
    loadProject(5);
    renderHook(() => usePendingRecordTarget(room(), send));
    expect(send).not.toHaveBeenCalled();
    expect(useDawStore.getState().pendingRecordTarget).toBeNull();
    expect(useDawStore.getState().recordScript).toBeNull();
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Not set: those words changed. Select them again in Edit.",
    );
  });

  it("names the moved spot for an insert", () => {
    const project = loadProject(0);
    const send = vi.fn();
    useDawStore.getState().setPendingRecordTarget({
      kind: "insert",
      at_sec: 20,
      source_map: sourceMapOf(project, 20, 20, [TRACK]),
    });
    loadProject(5);
    renderHook(() => usePendingRecordTarget(room(), send));
    expect(send).not.toHaveBeenCalled();
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Not set: the audio at that spot changed. Pick the spot again in Edit.",
    );
  });

  it.each([
    [
      "a landed take",
      { takes: [{ take_index: 0 }] } as Partial<RecordSnapshot>,
      "Not set: this room already has a take.",
    ],
    [
      "a take under way",
      { state: "recording" } as Partial<RecordSnapshot>,
      "Not set: a take is under way.",
    ],
    [
      "a paused take",
      { state: "paused" } as Partial<RecordSnapshot>,
      "Not set: a take is under way.",
    ],
    [
      "a room that has ended",
      { state: "stopped" } as Partial<RecordSnapshot>,
      "Not set: this room has ended.",
    ],
  ])("says the true reason for %s", (_name, over, text) => {
    loadProject(0);
    const send = vi.fn();
    useDawStore.getState().setPendingRecordTarget({ kind: "end" });
    renderHook(() => usePendingRecordTarget(room(over), send));
    expect(send).not.toHaveBeenCalled();
    expect(useDawStore.getState().statusAnnouncement).toBe(text);
  });

  const staleScript = {
    fromSec: 1,
    toSec: 2,
    trackIds: [TRACK],
    text: "…old line…",
  };

  it("drops a stale script when the words moved", () => {
    const project = loadProject(0);
    useDawStore.getState().setRecordScript(staleScript);
    useDawStore.getState().setPendingRecordTarget({
      ...replaceTargetOf({ start: 20, end: 30, trackIds: [TRACK] }, "…a line…"),
      source_map: sourceMapOf(project, 20, 30, [TRACK]),
    });
    loadProject(5);
    renderHook(() => usePendingRecordTarget(room(), vi.fn()));
    expect(useDawStore.getState().recordScript).toBeNull();
  });

  it("drops a stale script when the room cannot take the target", () => {
    loadProject(0);
    useDawStore.getState().setRecordScript(staleScript);
    useDawStore.getState().setPendingRecordTarget({ kind: "end" });
    renderHook(() =>
      usePendingRecordTarget(room({ state: "recording" }), vi.fn()),
    );
    expect(useDawStore.getState().recordScript).toBeNull();
  });

  it("drops a stale script when the target has no words to read", () => {
    loadProject(0);
    useDawStore.getState().setRecordScript(staleScript);
    useDawStore.getState().setPendingRecordTarget({ kind: "end" });
    renderHook(() => usePendingRecordTarget(room(), vi.fn()));
    expect(useDawStore.getState().recordScript).toBeNull();
  });

  it("waits while the room is busy", () => {
    loadProject(0);
    const send = vi.fn();
    useDawStore.getState().setPendingRecordTarget({ kind: "end" });
    const { rerender } = renderHook(
      ({ busy }) => usePendingRecordTarget({ ...room(), busy }, send),
      { initialProps: { busy: true } },
    );
    expect(send).not.toHaveBeenCalled();
    act(() => rerender({ busy: false }));
    expect(send).toHaveBeenCalledWith({ kind: "end" });
  });
});
