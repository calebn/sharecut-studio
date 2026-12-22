import { beforeEach, describe, expect, it, vi } from "vitest";
import { createStore } from "zustand/vanilla";
import { makeRangeTarget } from "../edit/rangeSelection";
import { clipRow, minimalProject, sampleTrack } from "../test/fixtures";
import type { LinkedReveal } from "../types/project";
import { batchDawWrites, useDawStore } from "./dawStore";
import {
  createSelectionSlice,
  localSelectionWriteSignal,
  selectionPatch,
} from "./selectionSlice";
import type { DawStore } from "./types";

beforeEach(() => useDawStore.getState().setSelection(null, null));

describe("local selection write ownership", () => {
  it("retains one write signal until an explicit empty clear", () => {
    const signal = localSelectionWriteSignal(useDawStore.getState);
    expect(localSelectionWriteSignal(useDawStore.getState)).toBe(signal);
    useDawStore.getState().setSelection(null, null);
    expect(signal.aborted).toBe(true);
    const next = localSelectionWriteSignal(useDawStore.getState);
    expect(next).not.toBe(signal);
    expect(next.aborted).toBe(false);
  });

  it("invalidates inside a batched no-op clear even when no store notification occurs", () => {
    const signal = localSelectionWriteSignal(useDawStore.getState);
    const changed = vi.fn();
    const unsubscribe = useDawStore.subscribe(changed);
    try {
      batchDawWrites(() => useDawStore.getState().setSelection(null, null));
      expect(changed).not.toHaveBeenCalled();
      expect(signal.aborted).toBe(true);
    } finally {
      unsubscribe();
    }
  });

  it("does not invalidate local intent when a wire selection patch is only computed", () => {
    const signal = localSelectionWriteSignal(useDawStore.getState);
    expect(selectionPatch(null, null, null, null, null).selection).toBeNull();
    expect(signal.aborted).toBe(false);
  });

  it("keeps independent stores' explicit writes separate", () => {
    const other = createStore<DawStore>()((...args) => ({
      ...useDawStore.getState(),
      ...createSelectionSlice(...args),
    }));
    const local = localSelectionWriteSignal(useDawStore.getState);
    const remoteStore = localSelectionWriteSignal(other.getState);
    other.getState().setSelection(null, null);
    expect(remoteStore.aborted).toBe(true);
    expect(local.aborted).toBe(false);
  });
});

describe("the tapped word", () => {
  const word = {
    trackId: "host",
    sourceId: null,
    wordIndex: 1,
    start: 10.5,
  };
  const tap = () => useDawStore.getState().setTappedWord(word);
  const reveal: LinkedReveal | null = null;
  const writers: [string, () => void][] = [
    [
      "setSelection",
      () =>
        useDawStore
          .getState()
          .setSelection({ kind: "track", trackId: "host" }, reveal),
    ],
    ["a clear", () => useDawStore.getState().setSelection(null, null)],
    [
      "selectClip",
      () => useDawStore.getState().selectClip("c", "host", {}, reveal),
    ],
    [
      "toggleTrackSelected",
      () => useDawStore.getState().toggleTrackSelected("host", false, reveal),
    ],
    [
      "selectTracks",
      () => useDawStore.getState().selectTracks(["host"], reveal),
    ],
    [
      "a remote selection",
      () =>
        useDawStore
          .getState()
          .adoptRemoteSelection({ kind: "track", trackId: "host" }),
    ],
  ];

  it.each(writers)("is dropped by %s", (_name, write) => {
    tap();
    write();
    expect(useDawStore.getState().tappedWord).toBeNull();
  });

  it("is dropped by a project switch", () => {
    useDawStore.getState().hydrate("/tmp/a", minimalProject());
    tap();
    useDawStore.getState().hydrate("/tmp/b", minimalProject());
    expect(useDawStore.getState().tappedWord).toBeNull();
  });

  it("stays through playing and seeking", () => {
    tap();
    useDawStore.getState().setIsPlaying(true);
    useDawStore.getState().setPlayheadSec(42);
    expect(useDawStore.getState().tappedWord).toEqual(word);
    useDawStore.getState().setIsPlaying(false);
  });
});

describe("followChapter", () => {
  const opening = { kind: "chapter", id: "Opening", time: 10 } as const;
  const interview = { kind: "chapter", id: "Interview", time: 10 } as const;

  it("moves the selection and an open Inspector to the renamed chapter", () => {
    useDawStore.setState({
      selection: opening,
      inspectorKey: "chapter:Opening",
    });
    useDawStore.getState().followChapter(opening, interview);
    expect(useDawStore.getState().selection).toEqual(interview);
    expect(useDawStore.getState().inspectorKey).toBe("chapter:Interview");
  });

  it("leaves a closed Inspector closed", () => {
    useDawStore.setState({ selection: opening, inspectorKey: null });
    useDawStore.getState().followChapter(opening, interview);
    expect(useDawStore.getState().selection).toEqual(interview);
    expect(useDawStore.getState().inspectorKey).toBeNull();
  });

  it("does nothing once another kind is selected", () => {
    useDawStore.setState({
      selection: { kind: "social", id: "social-1" },
      inspectorKey: null,
    });
    useDawStore.getState().followChapter(opening, interview);
    expect(useDawStore.getState().selection).toEqual({
      kind: "social",
      id: "social-1",
    });
  });

  it("does nothing once another chapter is selected", () => {
    const later = { kind: "chapter", id: "Opening", time: 12 } as const;
    useDawStore.setState({ selection: later, inspectorKey: null });
    useDawStore.getState().followChapter(opening, interview);
    expect(useDawStore.getState().selection).toEqual(later);
  });
});

describe("a chapter selection follows the project", () => {
  const chapter = (title: string, time: number) => ({ title, time });
  const withChapters = (...chapters: { title: string; time: number }[]) =>
    ({ chapters }) as never;
  const select = (id: string, time: number, key: string | null) =>
    useDawStore.setState({
      project: withChapters(chapter("Opening", 10), chapter("Outro", 90)),
      selection: { kind: "chapter", id, time },
      inspectorKey: key,
    });

  it("follows a rename or a Time move that undo, redo or a collaborator made", () => {
    select("Opening", 10, "chapter:Opening");
    useDawStore
      .getState()
      .setProject(withChapters(chapter("Cold open", 10), chapter("Outro", 90)));
    expect(useDawStore.getState().selection).toEqual({
      kind: "chapter",
      id: "Cold open",
      time: 10,
    });
    expect(useDawStore.getState().inspectorKey).toBe("chapter:Cold open");
    useDawStore
      .getState()
      .setProject(withChapters(chapter("Cold open", 20), chapter("Outro", 90)));
    expect(useDawStore.getState().selection).toEqual({
      kind: "chapter",
      id: "Cold open",
      time: 20,
    });
  });

  it("makes no reveal request when it follows", () => {
    select("Opening", 10, "chapter:Opening");
    useDawStore.setState({ linkedReveal: null });
    useDawStore
      .getState()
      .setProject(withChapters(chapter("Cold open", 10), chapter("Outro", 90)));
    expect(useDawStore.getState().selection).toMatchObject({
      id: "Cold open",
    });
    expect(useDawStore.getState().linkedReveal).toBeNull();
  });

  it("keeps a closed Inspector closed while following", () => {
    select("Opening", 10, null);
    useDawStore
      .getState()
      .setProject(withChapters(chapter("Cold open", 10), chapter("Outro", 90)));
    expect(useDawStore.getState().inspectorKey).toBeNull();
  });

  it("closes the selection and the Inspector once the chapter is gone", () => {
    select("Opening", 10, "chapter:Opening");
    useDawStore.getState().setProject(withChapters(chapter("Outro", 90)));
    expect(useDawStore.getState().selection).toBeNull();
    expect(useDawStore.getState().inspectorKey).toBeNull();
  });

  it("closes the selection when more than one chapter changed at once", () => {
    select("Opening", 10, "chapter:Opening");
    useDawStore
      .getState()
      .setProject(withChapters(chapter("Intro", 12), chapter("Wrap", 95)));
    expect(useDawStore.getState().selection).toBeNull();
  });

  it("leaves the selection alone while its chapter still exists", () => {
    select("Opening", 10, "chapter:Opening");
    useDawStore
      .getState()
      .setProject(withChapters(chapter("Opening", 10), chapter("Outro", 91)));
    expect(useDawStore.getState().selection).toEqual({
      kind: "chapter",
      id: "Opening",
      time: 10,
    });
    expect(useDawStore.getState().inspectorKey).toBe("chapter:Opening");
  });

  it("does not touch another kind of selection", () => {
    useDawStore.setState({
      project: withChapters(chapter("Opening", 10)),
      selection: { kind: "social", id: "social-1" },
      inspectorKey: null,
    });
    useDawStore.getState().setProject(withChapters());
    expect(useDawStore.getState().selection).toEqual({
      kind: "social",
      id: "social-1",
    });
  });
});

describe("the refine gate follows the suggestion that hit it", () => {
  const pending = (id: string) =>
    ({ kind: "pending", id, trackId: "host" }) as const;

  it("survives selecting the suggestion it names and drops on any other selection", () => {
    const { setSelection, setPendingRefineGate } = useDawStore.getState();
    setSelection(pending("a"), null);
    setPendingRefineGate("a");
    setSelection(pending("a"), null);
    expect(useDawStore.getState().pendingRefineGate).toBe("a");
    setSelection(pending("b"), null);
    expect(useDawStore.getState().pendingRefineGate).toBeNull();
    setSelection(pending("a"), null);
    expect(useDawStore.getState().pendingRefineGate).toBeNull();
  });

  it.each([
    [
      "a clip",
      () => useDawStore.getState().selectClip("c1", "host", undefined, null),
    ],
    ["a clear", () => useDawStore.getState().setSelection(null, null)],
  ])("drops on %s", (_name, select) => {
    useDawStore.getState().setPendingRefineGate("a");
    select();
    expect(useDawStore.getState().pendingRefineGate).toBeNull();
  });
});

describe("linked reveal requests", () => {
  const word = {
    kind: "transcriptRange",
    trackId: "host",
    startWordIndex: 1,
    endWordIndex: 2,
  } as const;
  const tag: LinkedReveal = { shownOn: ["script"] };
  const revision = () => useDawStore.getState().linkedReveal?.revision ?? 0;

  beforeEach(() => {
    const whole = clipRow({
      id: "c1",
      track_id: "host",
      source_id: null,
      source_start: 0,
      source_end: 20,
      timeline_start: 0,
      timeline_end: 20,
    });
    const project = minimalProject({
      tracks: [sampleTrack({ id: "host" }), sampleTrack({ id: "guest" })],
      clips: { tracks: { host: [whole] }, clip_count: 1 },
    });
    useDawStore.getState().hydrate("/tmp/linked.json", project);
    useDawStore.setState({ stage: "edit", linkedReveal: null });
    useDawStore.getState().setSelection(null, null);
  });

  it("stores one request with the next revision, the tag, the settled selection and the stage", () => {
    const before = revision();
    useDawStore.getState().setSelection(word, tag);
    const { linkedReveal, selection } = useDawStore.getState();
    expect(linkedReveal).toMatchObject({
      revision: before + 1,
      subject: "selection",
      shownOn: ["script"],
      force: false,
      stage: "edit",
    });
    expect(linkedReveal?.selection).toBe(selection);
  });

  it("carries the force flag", () => {
    useDawStore.getState().setSelection(word, { shownOn: [], force: true });
    expect(useDawStore.getState().linkedReveal).toMatchObject({
      shownOn: [],
      force: true,
    });
  });

  it("makes no request for a null tag and keeps the earlier one stale", () => {
    useDawStore.getState().setSelection(word, tag);
    const first = useDawStore.getState().linkedReveal;
    useDawStore.getState().setSelection({ ...word, endWordIndex: 3 }, null);
    const { linkedReveal, selection } = useDawStore.getState();
    expect(linkedReveal).toBe(first);
    expect(linkedReveal?.selection).not.toBe(selection);
  });

  it("makes no request when the selection is cleared", () => {
    useDawStore.getState().setSelection(word, tag);
    const first = useDawStore.getState().linkedReveal;
    useDawStore.getState().setSelection(null, tag);
    expect(useDawStore.getState().linkedReveal).toBe(first);
  });

  it("makes no request for the follow patches", () => {
    const chapter = { kind: "chapter", id: "Opening", time: 10 } as const;
    const renamed = { kind: "chapter", id: "Interview", time: 10 } as const;
    useDawStore.getState().setSelection(chapter, null);
    useDawStore.getState().followChapter(chapter, renamed);
    expect(useDawStore.getState().linkedReveal).toBeNull();
  });

  it("builds the request from selectionPatch", () => {
    const patch = selectionPatch(null, word, null, null, tag, {
      linkedReveal: null,
      stage: "edit",
      playheadSec: 0,
    });
    expect(patch.linkedReveal).toMatchObject({ shownOn: ["script"] });
    expect(patch.linkedReveal?.selection).toBe(patch.selection);
    expect(selectionPatch(null, word, null, null, null).linkedReveal).toBe(
      undefined,
    );
  });

  it("carries the tag through commitRange, selectClip, toggleTrackSelected and selectTracks", () => {
    const target = makeRangeTarget(
      useDawStore.getState().project!,
      [{ start: 5, end: 6 }],
      ["host"],
    )!;
    const timeline: LinkedReveal = { shownOn: ["timeline"] };
    const writes: Array<() => void> = [
      () => useDawStore.getState().commitRange(target, timeline),
      () => useDawStore.getState().selectClip("c1", "host", {}, timeline),
      () =>
        useDawStore.getState().toggleTrackSelected("guest", false, timeline),
      () => useDawStore.getState().selectTracks(["host", "guest"], timeline),
    ];
    for (const write of writes) {
      const before = revision();
      write();
      expect(useDawStore.getState().linkedReveal).toMatchObject({
        revision: before + 1,
        shownOn: ["timeline"],
      });
      expect(useDawStore.getState().linkedReveal?.selection).toBe(
        useDawStore.getState().selection,
      );
    }
  });

  it("makes no request from those writes with a null tag", () => {
    const before = useDawStore.getState().linkedReveal;
    useDawStore.getState().selectClip("c1", "host", {}, null);
    useDawStore.getState().toggleTrackSelected("guest", false, null);
    useDawStore.getState().selectTracks(["host"], null);
    expect(useDawStore.getState().linkedReveal).toBe(before);
  });
});
