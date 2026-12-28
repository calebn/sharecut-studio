import { act, renderHook, waitFor } from "@testing-library/react";
import {
  afterEach,
  beforeEach,
  describe,
  expect,
  it,
  onTestFinished,
  vi,
} from "vitest";
import {
  fetchVideoOverlays,
  keepOverlayFile,
  submitDocumentCommand,
} from "../api";
import { applyDocumentSnapshot } from "../document/applyDocumentUpdate";
import { resetDocumentAuthority } from "../document/authorityState";
import {
  beginDocumentDraft,
  finishDocumentDraft,
} from "../document/pendingDrafts";
import { useDawStore } from "../state/dawStore";
import { clipRow, minimalProject, sampleTrack } from "../test/fixtures";
import {
  overlayCommandReply,
  overlayEntry,
  overlayListResponse,
} from "../test/videoOverlaysFixtures";
import type { HistoryEntryId } from "../types/project";
import { useVideoOverlays } from "./useVideoOverlays";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  fetchVideoOverlays: vi.fn(),
  endOverlayCopy: vi.fn(async () => undefined),
  keepOverlayFile: vi.fn(),
  submitDocumentCommand: vi.fn(),
}));

const PROJECT_A = "/episodes/ep-a/episode.sharecut";
const PROJECT_B = "/episodes/ep-b/episode.sharecut";

const announceStatus = vi.fn();

/** The next reads list these overlays, as after a saved command. */
function serve(overlays: ReturnType<typeof overlayEntry>[]) {
  vi.mocked(fetchVideoOverlays).mockResolvedValue(
    overlayListResponse({ overlays }),
  );
}

describe("useVideoOverlays", () => {
  beforeEach(() => {
    vi.mocked(submitDocumentCommand).mockResolvedValue(overlayCommandReply());
    useDawStore.setState({ announceStatus });
    // Away from where the tests add theirs.
    serve([overlayEntry({ start_sec: 60, end_sec: 64 })]);
  });

  afterEach(() => {
    vi.resetAllMocks();
  });

  it("does not fetch when disabled or without a project path", () => {
    const { result: disabled } = renderHook(() =>
      useVideoOverlays({ enabled: false, projectPath: PROJECT_A }),
    );
    expect(disabled.current.visible).toBe(false);
    expect(disabled.current.loading).toBe(false);

    const { result: home } = renderHook(() =>
      useVideoOverlays({ enabled: true, projectPath: "" }),
    );
    expect(home.current.visible).toBe(false);
    expect(fetchVideoOverlays).not.toHaveBeenCalled();
  });

  it("respects strict visible === false sovereignty on audio-only projects", async () => {
    vi.mocked(fetchVideoOverlays).mockResolvedValue(
      overlayListResponse({ visible: false, overlays: [] }),
    );

    const { result } = renderHook(() =>
      useVideoOverlays({ enabled: true, projectPath: PROJECT_A }),
    );

    await waitFor(() => {
      expect(result.current.loading).toBe(false);
    });
    expect(result.current.visible).toBe(false);
    expect(result.current.overlays).toEqual([]);
  });

  it("loads overlays, sorts deterministically, and adds and removes one", async () => {
    const late = overlayEntry({
      id: "ov-late",
      z: 1,
      start_sec: 5,
      end_sec: 9,
    });
    const early = overlayEntry({
      id: "ov-early",
      z: 0,
      start_sec: 1,
      end_sec: 4,
    });
    const added = overlayEntry({
      id: "ov-new",
      kind: "broll",
      ref: "clip-broll",
      start_sec: 10,
      end_sec: 15,
      z: 0,
    });
    serve([late, early]);

    const { result } = renderHook(() =>
      useVideoOverlays({ enabled: true, projectPath: PROJECT_A }),
    );
    expect(result.current.loading).toBe(true);

    await waitFor(() => {
      expect(result.current.loading).toBe(false);
    });
    expect(result.current.overlays.map((ov) => ov.id)).toEqual([
      "ov-early",
      "ov-late",
    ]);

    act(() => {
      result.current.setKind("broll");
      result.current.setStartText("10");
      result.current.setEndText("15");
      result.current.setMediaPath("broll/desk.mp4");
    });
    vi.mocked(keepOverlayFile).mockResolvedValue({
      ref: "clip-broll",
      media_path: "broll/desk.mp4",
      kind: "broll",
    });
    serve([late, early, added]);
    await act(async () => {
      await result.current.addOverlay();
    });
    expect(submitDocumentCommand).toHaveBeenLastCalledWith(
      PROJECT_A,
      "AddOverlay",
      {
        kind: "broll",
        ref: "clip-broll",
        start: 10,
        end: 15,
        z: 0,
        media_path: "broll/desk.mp4",
      },
    );
    expect(announceStatus).toHaveBeenLastCalledWith("Added overlay", {
      undo: "head-2",
    });
    expect(result.current.overlays.map((ov) => ov.id)).toEqual([
      "ov-early",
      "ov-new",
      "ov-late",
    ]);

    serve([late, added]);
    await act(async () => {
      await result.current.removeOverlay("ov-early");
    });
    expect(submitDocumentCommand).toHaveBeenLastCalledWith(
      PROJECT_A,
      "RemoveOverlay",
      { overlay_id: "ov-early" },
    );
    expect(result.current.overlays.map((ov) => ov.id)).toEqual([
      "ov-new",
      "ov-late",
    ]);
  });

  it("blocks invalid end <= start bounds without hitting the API", async () => {
    const { result } = renderHook(() =>
      useVideoOverlays({ enabled: true, projectPath: PROJECT_A }),
    );
    await waitFor(() => {
      expect(result.current.visible).toBe(true);
    });

    act(() => {
      result.current.setRef("ada");
      result.current.setStartText("8");
      result.current.setEndText("4");
    });
    expect(result.current.addValidationError).toBe(
      "The end has to be after the start.",
    );

    await act(async () => {
      await result.current.addOverlay();
    });
    expect(submitDocumentCommand).not.toHaveBeenCalled();
    expect(result.current.error).toBe("The end has to be after the start.");

    act(() => {
      result.current.setEndText("12");
      result.current.setRowText("0");
    });
    expect(result.current.addValidationError).toBe(
      "Row has to be 1 or a higher whole number.",
    );
  });

  it("isolates inflight mutation rejections and drafts across project switches", async () => {
    let rejectAdd!: (err: Error) => void;
    vi.mocked(submitDocumentCommand).mockImplementation(
      () =>
        new Promise((_, reject) => {
          rejectAdd = reject;
        }),
    );

    const { result, rerender } = renderHook(
      ({ path }: { readonly path: string }) =>
        useVideoOverlays({ enabled: true, projectPath: path }),
      { initialProps: { path: PROJECT_A } },
    );
    await waitFor(() => {
      expect(result.current.visible).toBe(true);
    });

    vi.mocked(keepOverlayFile).mockResolvedValue({
      ref: "card",
      media_path: "card.png",
      kind: "still",
    });
    act(() => {
      result.current.setKind("still");
      result.current.setMediaPath("card.png");
    });
    let pendingPromise!: Promise<void>;
    act(() => {
      pendingPromise = result.current.addOverlay();
    });
    expect(result.current.busy).toBe(true);
    await waitFor(() => expect(submitDocumentCommand).toHaveBeenCalled());

    rerender({ path: PROJECT_B });
    expect(result.current.busy).toBe(false);
    expect(result.current.draft.kind).toBe("lower_third");

    await act(async () => {
      rejectAdd(new Error("Stale overlay error"));
      await pendingPromise;
    });
    expect(result.current.error).toBeNull();
  });

  it("supports inline edit validation, save, cancel, remove cleanup, and path isolation", async () => {
    const initialA = overlayEntry({
      id: "ov-1",
      kind: "lower_third",
      ref: "speaker-1",
      start_sec: 2,
      end_sec: 6,
      z: 0,
    });
    const otherA = overlayEntry({
      id: "ov-2",
      kind: "broll",
      ref: "desk-broll",
      start_sec: 10,
      end_sec: 14,
      z: 1,
    });
    const updatedA = overlayEntry({
      id: "ov-1",
      kind: "lower_third",
      ref: "speaker-2",
      start_sec: 3,
      end_sec: 8,
      z: 2,
    });
    const overlayB = overlayEntry({
      id: "ov-b",
      kind: "still",
      ref: "card-b",
      start_sec: 1,
      end_sec: 4,
      z: 0,
    });

    let servedA = [initialA, otherA];
    vi.mocked(fetchVideoOverlays).mockImplementation(async ({ projectPath }) =>
      overlayListResponse({
        overlays: projectPath === PROJECT_A ? servedA : [overlayB],
      }),
    );
    const { result, rerender } = renderHook(
      ({ path }: { readonly path: string }) =>
        useVideoOverlays({ enabled: true, projectPath: path }),
      { initialProps: { path: PROJECT_A } },
    );

    await waitFor(() => {
      expect(result.current.overlays).toHaveLength(2);
    });

    act(() => {
      result.current.startEditingOverlay("ov-1");
    });
    expect(result.current.editingOverlayId).toBe("ov-1");
    expect(result.current.editDraft).toEqual({
      startText: "0:02.0",
      endText: "0:06.0",
      rowText: "1",
      sourceStartText: "0:00.0",
      whole: false,
      sound: false,
      hasSound: null,
      soundMoved: false,
      name: "",
      subtitle: "",
      alignment: "left",
      ref: "speaker-1",
      mediaPath: "speaker-1",
    });

    // Invalid bounds & bad z & control chars are blocked without sending a command
    act(() => {
      result.current.setEditStartText("7");
      result.current.setEditEndText("6");
    });
    expect(result.current.editValidationError).toBe(
      "The end has to be after the start.",
    );
    await act(async () => {
      await result.current.saveOverlayEdit();
    });
    expect(submitDocumentCommand).not.toHaveBeenCalled();
    expect(result.current.error).toBe("The end has to be after the start.");

    act(() => {
      result.current.setEditStartText("-1");
      result.current.setEditEndText("6");
    });
    expect(result.current.editValidationError).toBe(
      "Start needs a time. Type it like 1:30.5, or in seconds.",
    );

    act(() => {
      result.current.setEditStartText("3");
      result.current.setEditEndText("8");
      result.current.setEditRowText("0");
    });
    expect(result.current.editValidationError).toBe(
      "Row has to be 1 or a higher whole number.",
    );

    act(() => {
      result.current.setEditRowText("3");
      result.current.setEditRef("bad\nid");
    });
    expect(result.current.editValidationError).toBe("Choose a person.");

    // A valid edit saves as one command and clears editing state
    act(() => {
      result.current.setEditRef("speaker-2");
    });
    expect(result.current.editValidationError).toBeNull();
    servedA = [otherA, updatedA];
    await act(async () => {
      await result.current.saveOverlayEdit();
    });
    expect(submitDocumentCommand).toHaveBeenCalledExactlyOnceWith(
      PROJECT_A,
      "UpdateOverlay",
      { overlay_id: "ov-1", ref: "speaker-2", start: 3, end: 8, z: 2 },
    );
    expect(announceStatus).toHaveBeenLastCalledWith("Changed overlay", {
      undo: "head-2",
    });
    expect(result.current.editingOverlayId).toBeNull();
    expect(result.current.editDraft).toBeNull();
    expect(result.current.overlays.map((o) => o.ref)).toEqual([
      "desk-broll",
      "speaker-2",
    ]);

    // Cancel clears editing state
    act(() => {
      result.current.startEditingOverlay("ov-2");
    });
    expect(result.current.editingOverlayId).toBe("ov-2");
    act(() => {
      result.current.cancelEditingOverlay();
    });
    expect(result.current.editingOverlayId).toBeNull();
    expect(result.current.editDraft).toBeNull();

    // Removing the currently edited overlay clears edit state
    act(() => {
      result.current.startEditingOverlay("ov-2");
    });
    servedA = [updatedA];
    await act(async () => {
      await result.current.removeOverlay("ov-2");
    });
    expect(result.current.editingOverlayId).toBeNull();
    expect(result.current.editDraft).toBeNull();

    // Switching projects isolates edit state
    act(() => {
      result.current.startEditingOverlay("ov-1");
    });
    expect(result.current.editingOverlayId).toBe("ov-1");
    rerender({ path: PROJECT_B });
    await waitFor(() => {
      expect(result.current.overlays.map((o) => o.id)).toEqual(["ov-b"]);
    });
    expect(result.current.editingOverlayId).toBeNull();
    expect(result.current.editDraft).toBeNull();
  });

  it("takes a chosen file's kind and length, and adds it once the show has it", async () => {
    let kept!: (file: Awaited<ReturnType<typeof keepOverlayFile>>) => void;
    vi.mocked(keepOverlayFile).mockReturnValue(
      new Promise((resolve) => {
        kept = resolve;
      }),
    );
    const { result } = renderHook(() =>
      useVideoOverlays({ enabled: true, projectPath: PROJECT_A }),
    );
    await waitFor(() => expect(result.current.loading).toBe(false));
    act(() => {
      result.current.setStartText("10");
      result.current.setSourceStartText("3");
    });
    const file = "/Users/ada/Movies/Beach.mov";
    act(() =>
      result.current.chooseFile({
        path: file,
        kind: "broll",
        durationSec: 6,
        hasSound: true,
      }),
    );
    expect(result.current.draft).toMatchObject({
      kind: "broll",
      mediaPath: file,
      endText: "0:16.0",
      sourceStartText: "0:00.0",
    });

    let adding!: Promise<void>;
    act(() => {
      adding = result.current.addOverlay();
    });
    await waitFor(() => expect(result.current.copyId).not.toBeNull());
    expect(keepOverlayFile).toHaveBeenCalledWith(
      PROJECT_A,
      { file, kind: "broll", sound: false },
      result.current.copyId,
      expect.any(AbortSignal),
    );
    expect(submitDocumentCommand).not.toHaveBeenCalled();
    await act(async () => {
      kept({
        ref: "beach",
        media_path: "raw/overlays/Beach.mov",
        kind: "broll",
      });
      await adding;
    });
    expect(submitDocumentCommand).toHaveBeenCalledExactlyOnceWith(
      PROJECT_A,
      "AddOverlay",
      {
        kind: "broll",
        ref: "beach",
        start: 10,
        end: 16,
        z: 0,
        media_path: "raw/overlays/Beach.mov",
      },
    );
    expect(result.current.copyId).toBeNull();
    expect(result.current.draft.mediaPath).toBe("");
  });

  describe("when someone cuts earlier in the show while the file is copied", () => {
    const show = (head: string) =>
      minimalProject({
        project_path: PROJECT_A,
        history: {
          ...minimalProject().history,
          head_id: head as HistoryEntryId,
        },
      });

    beforeEach(() => {
      useDawStore.setState({
        projectPath: PROJECT_A,
        project: show("before"),
      });
    });
    afterEach(() => {
      useDawStore.setState({ projectPath: "", project: null });
    });

    /** Presses the button, and lands the cut before the file is there. */
    async function pressAndCut(press: () => Promise<void>) {
      let kept!: (file: Awaited<ReturnType<typeof keepOverlayFile>>) => void;
      vi.mocked(keepOverlayFile).mockReturnValue(
        new Promise((resolve) => {
          kept = resolve;
        }),
      );
      let done!: Promise<void>;
      act(() => {
        done = press();
      });
      await waitFor(() => expect(keepOverlayFile).toHaveBeenCalled());
      act(() => useDawStore.setState({ project: show("after") }));
      await act(async () => {
        kept({
          ref: "beach",
          media_path: "raw/overlays/Beach.mov",
          kind: "broll",
        });
        await done;
      });
    }

    it("sends the times with the show that they were picked in", async () => {
      const { result } = renderHook(() =>
        useVideoOverlays({ enabled: true, projectPath: PROJECT_A }),
      );
      await waitFor(() => expect(result.current.loading).toBe(false));
      act(() => result.current.setStartText("120"));
      act(() =>
        result.current.chooseFile({
          path: "/Users/ada/Beach.mov",
          kind: "broll",
          durationSec: 6,
          hasSound: true,
        }),
      );
      await pressAndCut(() => result.current.addOverlay());
      expect(submitDocumentCommand).toHaveBeenCalledExactlyOnceWith(
        PROJECT_A,
        "AddOverlay",
        expect.objectContaining({
          start: 120,
          end: 126,
          times_head_id: "before",
        }),
      );
    });

    it.each([
      ["", false],
      [" that the host has, also while an own trim is on its way", true],
    ])("sends the times with the show at the press%s", async (_, trimming) => {
      if (trimming) {
        resetDocumentAuthority(PROJECT_A);
        beginDocumentDraft("trim", "TrimClipEdge", {
          clip_id: "c1",
          edge: "out",
          source_sec: 5,
          mode: "ripple",
        });
        onTestFinished(() => {
          resetDocumentAuthority(PROJECT_A);
        });
      }
      serve([overlayEntry({ id: "ov", start_sec: 120, end_sec: 130 })]);
      const { result } = renderHook(() =>
        useVideoOverlays({ enabled: true, projectPath: PROJECT_A }),
      );
      await waitFor(() => expect(result.current.overlays).toHaveLength(1));
      act(() => result.current.startEditingOverlay("ov"));
      act(() => result.current.setEditEndText("2:06"));
      await act(async () => {
        const saved = result.current.saveOverlayEdit();
        useDawStore.setState({ project: show("after") });
        await saved;
      });
      expect(submitDocumentCommand).toHaveBeenCalledExactlyOnceWith(
        PROJECT_A,
        "TrimOverlay",
        { overlay_id: "ov", end: 126, times_head_id: "before" },
      );
    });

    const FILE_CHANGE = {
      overlay_id: "ov",
      ref: "beach",
      media_path: "raw/overlays/Beach.mov",
    };
    it.each([
      ["a typed time", "2:06", { end: 126, times_head_id: "before" }],
      ["only another file, and no time", null, {}],
    ])("saves an edit with %s", async (_, endText, times) => {
      serve([
        overlayEntry({
          id: "ov",
          kind: "broll",
          ref: "old",
          media_path: "raw/old.mov",
          start_sec: 120,
          end_sec: 130,
        }),
      ]);
      const { result } = renderHook(() =>
        useVideoOverlays({ enabled: true, projectPath: PROJECT_A }),
      );
      await waitFor(() => expect(result.current.overlays).toHaveLength(1));
      act(() => result.current.startEditingOverlay("ov"));
      act(() => result.current.setEditMediaPath("/Users/ada/Beach.mov"));
      if (endText !== null) act(() => result.current.setEditEndText(endText));
      await pressAndCut(() => result.current.saveOverlayEdit());
      expect(submitDocumentCommand).toHaveBeenCalledExactlyOnceWith(
        PROJECT_A,
        "UpdateOverlay",
        { ...FILE_CHANGE, ...times },
      );
    });
  });

  it("adds nothing when the file can't be kept, and keeps what was typed", async () => {
    vi.mocked(keepOverlayFile).mockRejectedValue(
      new Error("notes.txt isn't a picture or video that ShareCut can show."),
    );
    const { result } = renderHook(() =>
      useVideoOverlays({ enabled: true, projectPath: PROJECT_A }),
    );
    await waitFor(() => expect(result.current.loading).toBe(false));
    act(() => {
      result.current.setKind("still");
      result.current.setMediaPath("notes.txt");
    });
    await act(async () => {
      await result.current.addOverlay();
    });
    expect(result.current.error).toContain("isn't a picture or video");
    expect(result.current.copyId).toBeNull();
    expect(result.current.draft.mediaPath).toBe("notes.txt");
    expect(submitDocumentCommand).not.toHaveBeenCalled();
  });

  it("sends nothing to a show that was left while its file was copied", async () => {
    let kept!: (file: Awaited<ReturnType<typeof keepOverlayFile>>) => void;
    vi.mocked(keepOverlayFile).mockReturnValue(
      new Promise((resolve) => {
        kept = resolve;
      }),
    );
    const { result, rerender } = renderHook(
      ({ path }: { readonly path: string }) =>
        useVideoOverlays({ enabled: true, projectPath: path }),
      { initialProps: { path: PROJECT_A } },
    );
    await waitFor(() => expect(result.current.loading).toBe(false));
    act(() => {
      result.current.setKind("still");
      result.current.setMediaPath("a.png");
    });
    let adding!: Promise<void>;
    act(() => {
      adding = result.current.addOverlay();
    });
    await waitFor(() => expect(result.current.copyId).not.toBeNull());
    rerender({ path: PROJECT_B });
    expect(result.current.copyId).toBeNull();
    await act(async () => {
      kept({ ref: "a", media_path: "a.png", kind: "still" });
      await adding;
    });
    expect(submitDocumentCommand).not.toHaveBeenCalled();
    expect(result.current.error).toBeNull();
  });

  it("goes on adding a file after the panel is closed, and says how it went", async () => {
    useDawStore.setState({ projectPath: PROJECT_A });
    type Kept = Awaited<ReturnType<typeof keepOverlayFile>>;
    const waiting: {
      readonly resolve: (kept: Kept) => void;
      readonly reject: (reason: Error) => void;
    }[] = [];
    vi.mocked(keepOverlayFile).mockImplementation(
      () =>
        new Promise((resolve, reject) => {
          waiting.push({ resolve, reject });
        }),
    );
    const addAndClose = async () => {
      const { result, unmount } = renderHook(() =>
        useVideoOverlays({ enabled: true, projectPath: PROJECT_A }),
      );
      await waitFor(() => expect(result.current.loading).toBe(false));
      act(() => {
        result.current.setKind("still");
        result.current.setMediaPath("/Users/ada/a.png");
      });
      let adding!: Promise<void>;
      act(() => {
        adding = result.current.addOverlay();
      });
      unmount();
      return adding;
    };
    const file = { ref: "a", media_path: "raw/a.png", kind: "still" } as const;

    const added = addAndClose();
    await waitFor(() => expect(waiting).toHaveLength(1));
    waiting[0]!.resolve(file);
    await added;
    expect(submitDocumentCommand).toHaveBeenCalledOnce();
    expect(announceStatus).toHaveBeenLastCalledWith("Added overlay", {
      undo: "head-2",
    });

    const failed = addAndClose();
    await waitFor(() => expect(waiting).toHaveLength(2));
    waiting[1]!.reject(new Error("The disk is full."));
    await failed;
    expect(announceStatus).toHaveBeenLastCalledWith(
      "Could not save the overlay change: The disk is full.",
      { tone: "error" },
    );

    // Another show was opened since.
    const left = addAndClose();
    await waitFor(() => expect(waiting).toHaveLength(3));
    useDawStore.setState({ projectPath: PROJECT_B });
    waiting[2]!.resolve(file);
    await left;
    expect(submitDocumentCommand).toHaveBeenCalledOnce();
    useDawStore.setState({ projectPath: "" });
  });

  it("says what failed after the panel is closed, whatever the edit was", async () => {
    useDawStore.setState({ projectPath: PROJECT_A });
    serve([overlayEntry({ id: "ov-1" })]);
    let refuse!: (reason: Error) => void;
    vi.mocked(submitDocumentCommand).mockReturnValue(
      new Promise((_, reject) => {
        refuse = reject;
      }),
    );
    const { result, unmount } = renderHook(() =>
      useVideoOverlays({ enabled: true, projectPath: PROJECT_A }),
    );
    await waitFor(() => expect(result.current.overlays).toHaveLength(1));
    let removing!: Promise<void>;
    act(() => {
      removing = result.current.removeOverlay("ov-1");
    });
    await waitFor(() => expect(submitDocumentCommand).toHaveBeenCalled());
    unmount();
    refuse(new Error("The show is read-only."));
    await removing;
    expect(announceStatus).toHaveBeenLastCalledWith(
      "Could not save the overlay change: The show is read-only.",
      { tone: "error" },
    );
    useDawStore.setState({ projectPath: "" });
  });

  it("leaves another overlay's copy alone when an edit is cancelled", async () => {
    serve([overlayEntry({ id: "ov-1" })]);
    let kept!: (file: Awaited<ReturnType<typeof keepOverlayFile>>) => void;
    vi.mocked(keepOverlayFile).mockReturnValue(
      new Promise((resolve) => {
        kept = resolve;
      }),
    );
    const { result } = renderHook(() =>
      useVideoOverlays({ enabled: true, projectPath: PROJECT_A }),
    );
    await waitFor(() => expect(result.current.overlays).toHaveLength(1));
    act(() => {
      result.current.startEditingOverlay("ov-1");
      result.current.setKind("still");
      result.current.setMediaPath("a.png");
      result.current.setRowText("2");
    });
    let adding!: Promise<void>;
    act(() => {
      adding = result.current.addOverlay();
    });
    await waitFor(() => expect(result.current.copyId).not.toBeNull());
    act(() => result.current.cancelEditingOverlay());
    expect(result.current.editingOverlayId).toBeNull();
    await act(async () => {
      kept({ ref: "a", media_path: "a.png", kind: "still" });
      await adding;
    });
    expect(submitDocumentCommand).toHaveBeenCalledExactlyOnceWith(
      PROJECT_A,
      "AddOverlay",
      expect.objectContaining({ ref: "a" }),
    );
  });

  it("keeps a clip's start when its own file is chosen again, and drops one typed for another", async () => {
    serve([
      overlayEntry({
        id: "ov-roll",
        kind: "broll",
        ref: "desk",
        media_path: "raw/desk.mp4",
        start_sec: 1,
        end_sec: 5,
        source_start: 3,
      }),
    ]);
    const { result } = renderHook(() =>
      useVideoOverlays({ enabled: true, projectPath: PROJECT_A }),
    );
    await waitFor(() => expect(result.current.overlays).toHaveLength(1));
    vi.mocked(keepOverlayFile).mockResolvedValue({
      ref: "desk",
      media_path: "raw/desk.mp4",
      kind: "broll",
    });
    act(() => result.current.startEditingOverlay("ov-roll"));
    act(() => result.current.setEditMediaPath("/show/raw/desk.mp4"));
    await act(() => result.current.saveOverlayEdit());
    expect(submitDocumentCommand).not.toHaveBeenCalled();

    act(() => result.current.startEditingOverlay("ov-roll"));
    act(() => result.current.setEditSourceStartText("5"));
    act(() => result.current.setEditMediaPath("/Users/ada/new.mp4"));
    expect(result.current.editDraft?.sourceStartText).toBe("0:00.0");
    act(() => result.current.setEditSourceStartText("2"));
    vi.mocked(keepOverlayFile).mockResolvedValue({
      ref: "new",
      media_path: "raw/overlays/new.mp4",
      kind: "broll",
    });
    await act(() => result.current.saveOverlayEdit());
    expect(submitDocumentCommand).toHaveBeenLastCalledWith(
      PROJECT_A,
      "UpdateOverlay",
      {
        overlay_id: "ov-roll",
        ref: "new",
        media_path: "raw/overlays/new.mp4",
        source_start: 2,
      },
    );
  });

  it("ends the copy of an edit that is cancelled", async () => {
    serve([
      overlayEntry({
        id: "ov-roll",
        kind: "broll",
        ref: "desk",
        media_path: "raw/desk.mp4",
        source_start: 3,
      }),
    ]);
    let ended: AbortSignal | undefined;
    vi.mocked(keepOverlayFile).mockImplementation(
      (_path, _file, _copyId, signal) =>
        new Promise((_, reject) => {
          ended = signal;
          signal?.addEventListener("abort", () => reject(signal.reason));
        }),
    );
    const { result } = renderHook(() =>
      useVideoOverlays({ enabled: true, projectPath: PROJECT_A }),
    );
    await waitFor(() => expect(result.current.overlays).toHaveLength(1));
    act(() => result.current.startEditingOverlay("ov-roll"));
    expect(result.current.editDraft?.sourceStartText).toBe("0:03.0");
    act(() => result.current.setEditMediaPath("/Users/ada/new.mp4"));
    // Three seconds into the old clip means nothing in the new one.
    expect(result.current.editDraft?.sourceStartText).toBe("0:00.0");
    act(() => result.current.setEditMediaPath("raw/desk.mp4"));
    expect(result.current.editDraft?.sourceStartText).toBe("0:03.0");
    act(() => result.current.setEditMediaPath("/Users/ada/new.mp4"));
    let saving!: Promise<void>;
    act(() => {
      saving = result.current.saveOverlayEdit();
    });
    await waitFor(() => expect(result.current.copyId).not.toBeNull());
    await act(async () => {
      result.current.cancelEditingOverlay();
      await saving;
    });
    expect(ended?.aborted).toBe(true);
    expect(result.current.editingOverlayId).toBeNull();
    expect(result.current.busy).toBe(false);
    expect(result.current.error).toBeNull();
    expect(submitDocumentCommand).not.toHaveBeenCalled();
  });

  it("gives an overlay another file, and only when it was changed", async () => {
    const still = overlayEntry({
      id: "ov-still",
      kind: "still",
      ref: "card",
      media_path: "raw/card.png",
      start_sec: 1,
      end_sec: 5,
    });
    serve([still]);
    vi.mocked(keepOverlayFile).mockResolvedValue({
      ref: "logo",
      media_path: "raw/overlays/logo.png",
      kind: "still",
    });
    const { result } = renderHook(() =>
      useVideoOverlays({ enabled: true, projectPath: PROJECT_A }),
    );
    await waitFor(() => expect(result.current.overlays).toHaveLength(1));
    act(() => result.current.startEditingOverlay("ov-still"));
    expect(result.current.editDraft?.mediaPath).toBe("raw/card.png");
    act(() => result.current.setEditEndText("6"));
    await act(() => result.current.saveOverlayEdit());
    expect(keepOverlayFile).not.toHaveBeenCalled();
    expect(submitDocumentCommand).toHaveBeenLastCalledWith(
      PROJECT_A,
      "TrimOverlay",
      { overlay_id: "ov-still", end: 6 },
    );

    act(() => result.current.startEditingOverlay("ov-still"));
    act(() => result.current.setEditMediaPath("/Users/ada/logo.png"));
    await act(() => result.current.saveOverlayEdit());
    expect(submitDocumentCommand).toHaveBeenLastCalledWith(
      PROJECT_A,
      "UpdateOverlay",
      {
        overlay_id: "ov-still",
        ref: "logo",
        media_path: "raw/overlays/logo.png",
      },
    );
    expect(result.current.editingOverlayId).toBeNull();

    // The same file under another path changes nothing, so there is no edit to undo.
    vi.mocked(submitDocumentCommand).mockClear();
    vi.mocked(keepOverlayFile).mockResolvedValue({
      ref: "card",
      media_path: "raw/card.png",
      kind: "still",
    });
    act(() => result.current.startEditingOverlay("ov-still"));
    act(() => result.current.setEditMediaPath("raw/../raw/card.png"));
    await act(() => result.current.saveOverlayEdit());
    expect(submitDocumentCommand).not.toHaveBeenCalled();
    expect(result.current.editingOverlayId).toBeNull();
  });

  it("sends a move when a b-roll keeps its length", async () => {
    const broll = overlayEntry({
      id: "ov-broll",
      kind: "broll",
      ref: "desk-broll",
      start_sec: 10,
      end_sec: 14,
      z: 1,
    });
    serve([broll]);

    const { result } = renderHook(() =>
      useVideoOverlays({ enabled: true, projectPath: PROJECT_A }),
    );
    await waitFor(() => {
      expect(result.current.overlays).toHaveLength(1);
    });

    act(() => {
      result.current.startEditingOverlay("ov-broll");
    });
    act(() => {
      result.current.setEditStartText("5");
      result.current.setEditEndText("9");
      result.current.setEditRowText("1");
    });
    await act(async () => {
      await result.current.saveOverlayEdit();
    });

    expect(submitDocumentCommand).toHaveBeenCalledExactlyOnceWith(
      PROJECT_A,
      "MoveOverlay",
      { overlay_id: "ov-broll", start: 5, z: 0 },
    );
  });

  it("reads the list again when the history moves, so an Undo shows", async () => {
    const { result, rerender } = renderHook(
      ({ historyHead }: { readonly historyHead: string }) =>
        useVideoOverlays({
          enabled: true,
          projectPath: PROJECT_A,
          historyHead,
        }),
      { initialProps: { historyHead: "head-2" } },
    );
    await waitFor(() => expect(result.current.overlays).toHaveLength(1));

    serve([]);
    rerender({ historyHead: "head-1" });
    await waitFor(() => expect(result.current.overlays).toHaveLength(0));
    expect(result.current.visible).toBe(true);
  });

  it("follows a cut in the open edit form, and finishes a save whose reply moves the history", async () => {
    serve([overlayEntry({ id: "ov-1", start_sec: 20, end_sec: 26 })]);
    const { result, rerender } = renderHook(
      ({ historyHead }: { readonly historyHead: string }) =>
        useVideoOverlays({
          enabled: true,
          projectPath: PROJECT_A,
          historyHead,
        }),
      { initialProps: { historyHead: "head-1" } },
    );
    await waitFor(() => expect(result.current.overlays).toHaveLength(1));
    act(() => result.current.startEditingOverlay("ov-1"));
    act(() => result.current.setEditRef("guest"));

    serve([overlayEntry({ id: "ov-1", start_sec: 17, end_sec: 23 })]);
    rerender({ historyHead: "head-2" });
    await waitFor(() => expect(result.current.overlays[0]?.start_sec).toBe(17));
    expect(result.current.editDraft).toMatchObject({
      startText: "0:17.0",
      endText: "0:23.0",
      ref: "guest",
    });

    // Studio takes in the new project before the command's own reply is in.
    let answer: (reply: ReturnType<typeof overlayCommandReply>) => void = () =>
      undefined;
    vi.mocked(submitDocumentCommand).mockReturnValueOnce(
      new Promise((resolve) => {
        answer = resolve;
      }),
    );
    let saving: Promise<void> = Promise.resolve();
    act(() => {
      saving = result.current.saveOverlayEdit();
    });
    rerender({ historyHead: "head-3" });
    await act(async () => {
      answer(overlayCommandReply());
      await saving;
    });
    expect(submitDocumentCommand).toHaveBeenCalledExactlyOnceWith(
      PROJECT_A,
      "UpdateOverlay",
      { overlay_id: "ov-1", ref: "guest" },
    );
    expect(announceStatus).toHaveBeenCalledExactlyOnceWith("Changed overlay", {
      undo: "head-2",
    });
    expect(result.current.editingOverlayId).toBeNull();
  });

  it("says a change is queued offline, stays quiet when nothing changed, and shows a refusal", async () => {
    const { result } = renderHook(() =>
      useVideoOverlays({ enabled: true, projectPath: PROJECT_A }),
    );
    await waitFor(() => expect(result.current.visible).toBe(true));
    const remove = () =>
      act(async () => {
        await result.current.removeOverlay("ov-1");
      });

    vi.mocked(submitDocumentCommand).mockResolvedValueOnce({ queued: true });
    vi.mocked(fetchVideoOverlays).mockRejectedValue(new Error("Offline"));
    await remove();
    expect(result.current.error).toBeNull();
    vi.mocked(fetchVideoOverlays).mockResolvedValue(overlayListResponse());
    expect(announceStatus).toHaveBeenCalledExactlyOnceWith(
      "Overlay change queued. Reconnect to send it.",
    );

    announceStatus.mockClear();
    vi.mocked(submitDocumentCommand).mockResolvedValueOnce({
      command: { payload: { result: { changed: false } } },
    });
    await remove();
    expect(announceStatus).not.toHaveBeenCalled();
    expect(result.current.error).toBeNull();

    vi.mocked(submitDocumentCommand).mockRejectedValueOnce(
      new Error("That overlay isn't in the show any more."),
    );
    await remove();
    expect(announceStatus).not.toHaveBeenCalled();
    expect(result.current.error).toBe(
      "That overlay isn't in the show any more.",
    );
  });

  it("puts an overlay on the bottom row on a phone, and handles desktop↔phone flips", async () => {
    const highRow = overlayEntry({
      id: "ov-high",
      kind: "lower_third",
      ref: "speaker-1",
      start_sec: 2,
      end_sec: 6,
      z: 2,
    });
    vi.mocked(fetchVideoOverlays).mockResolvedValue(
      overlayListResponse({ overlays: [highRow] }),
    );

    const { result, rerender } = renderHook(
      ({ isPhone }: { readonly isPhone: boolean }) =>
        useVideoOverlays({ enabled: true, projectPath: PROJECT_A, isPhone }),
      { initialProps: { isPhone: false } },
    );
    await waitFor(() => expect(result.current.visible).toBe(true));
    expect(result.current.isPhone).toBe(false);

    // A row that isn't one blocks the add; a phone has one row and takes no other.
    act(() => {
      result.current.setRef("ada");
      result.current.setStartText("0:10");
      result.current.setEndText("0:14");
      result.current.setRowText("0");
    });
    expect(result.current.addValidationError).toBe(
      "Row has to be 1 or a higher whole number.",
    );

    rerender({ isPhone: true });
    expect(result.current.isPhone).toBe(true);
    expect(result.current.addValidationError).toBeNull();

    await act(async () => {
      await result.current.addOverlay();
    });
    expect(submitDocumentCommand).toHaveBeenLastCalledWith(
      PROJECT_A,
      "AddOverlay",
      expect.objectContaining({ z: 0 }),
    );

    // Editing a z>0 overlay on phone allows an immediate save to row 0.
    act(() => {
      result.current.startEditingOverlay("ov-high");
    });
    expect(result.current.editValidationError).toBeNull();
    await act(async () => {
      await result.current.saveOverlayEdit();
    });
    expect(submitDocumentCommand).toHaveBeenLastCalledWith(
      PROJECT_A,
      "UpdateOverlay",
      { overlay_id: "ov-high", z: 0 },
    );

    // Flipping back to desktop checks the row again.
    rerender({ isPhone: false });
    expect(result.current.isPhone).toBe(false);
    expect(result.current.addValidationError).toBe(
      "Row has to be 1 or a higher whole number.",
    );
  });

  it("rebases an overlay added after a queued offline ripple trim back to the saved head", async () => {
    const preTrim = minimalProject({
      project_path: PROJECT_A,
      tracks: [sampleTrack({ id: "host", role: "dialogue" })],
      clips: {
        tracks: {
          host: [
            clipRow({
              id: "c1",
              track_id: "host",
              source_start: 0,
              source_end: 15,
              timeline_start: 0,
              timeline_end: 15,
              source_duration_sec: 60,
            }),
          ],
        },
        clip_count: 1,
      },
      history: {
        ...minimalProject().history,
        head_id: "before" as HistoryEntryId,
      },
    });
    resetDocumentAuthority(PROJECT_A);
    useDawStore.setState({ projectPath: PROJECT_A, project: preTrim });
    applyDocumentSnapshot({ server_seq: 1, project: preTrim });
    beginDocumentDraft("trim-1", "TrimClipEdge", {
      clip_id: "c1",
      edge: "out",
      source_sec: 10,
      mode: "ripple",
    });
    onTestFinished(() => {
      finishDocumentDraft("trim-1");
      resetDocumentAuthority(PROJECT_A);
      useDawStore.setState({ projectPath: "", project: null });
    });

    const { result } = renderHook(() =>
      useVideoOverlays({ enabled: true, projectPath: PROJECT_A }),
    );
    await waitFor(() => expect(result.current.loading).toBe(false));
    act(() => {
      result.current.setRef("ada");
      result.current.setStartText("20");
      result.current.setEndText("25");
    });
    await act(async () => {
      await result.current.addOverlay();
    });
    expect(submitDocumentCommand).toHaveBeenLastCalledWith(
      PROJECT_A,
      "AddOverlay",
      expect.objectContaining({
        start: 25,
        end: 30,
        times_head_id: "before",
      }),
    );
  });

  it("rebases an overlay file upload across a queued ripple trim even after the trim settles", async () => {
    const preTrim = minimalProject({
      project_path: PROJECT_A,
      tracks: [sampleTrack({ id: "host", role: "dialogue" })],
      clips: {
        tracks: {
          host: [
            clipRow({
              id: "c1",
              track_id: "host",
              source_start: 0,
              source_end: 15,
              timeline_start: 0,
              timeline_end: 15,
              source_duration_sec: 60,
            }),
          ],
        },
        clip_count: 1,
      },
      history: {
        ...minimalProject().history,
        head_id: "before" as HistoryEntryId,
      },
    });
    resetDocumentAuthority(PROJECT_A);
    useDawStore.setState({ projectPath: PROJECT_A, project: preTrim });
    applyDocumentSnapshot({ server_seq: 1, project: preTrim });
    beginDocumentDraft("trim-1", "TrimClipEdge", {
      clip_id: "c1",
      edge: "out",
      source_sec: 10,
      mode: "ripple",
    });
    onTestFinished(() => {
      finishDocumentDraft("trim-1");
      resetDocumentAuthority(PROJECT_A);
      useDawStore.setState({ projectPath: "", project: null });
    });

    let kept!: (file: Awaited<ReturnType<typeof keepOverlayFile>>) => void;
    vi.mocked(keepOverlayFile).mockReturnValue(
      new Promise((resolve) => {
        kept = resolve;
      }),
    );
    const { result } = renderHook(() =>
      useVideoOverlays({ enabled: true, projectPath: PROJECT_A }),
    );
    await waitFor(() => expect(result.current.loading).toBe(false));
    act(() => result.current.setStartText("20"));
    act(() =>
      result.current.chooseFile({
        path: "/Users/ada/Beach.mov",
        kind: "broll",
        durationSec: 6,
        hasSound: true,
      }),
    );
    let done!: Promise<void>;
    act(() => {
      done = result.current.addOverlay();
    });
    await waitFor(() => expect(keepOverlayFile).toHaveBeenCalled());
    // Simulate the queued trim landing on the server while the overlay file copy was still running.
    finishDocumentDraft("trim-1");
    await act(async () => {
      kept({
        ref: "beach",
        media_path: "raw/overlays/Beach.mov",
        kind: "broll",
      });
      await done;
    });
    expect(submitDocumentCommand).toHaveBeenLastCalledWith(
      PROJECT_A,
      "AddOverlay",
      expect.objectContaining({
        start: 25,
        end: 31,
        times_head_id: "before",
      }),
    );
  });
});
