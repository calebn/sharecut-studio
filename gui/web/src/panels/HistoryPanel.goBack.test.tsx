import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  deleteSnapshot,
  loadHistoryDiff,
  loadHistoryPreview,
  renameSnapshot,
  saveSnapshot,
  submitDocumentCommand,
} from "../api";
import { clearRegisteredCommands, execute } from "../commands/execute";
import {
  _resetHistoryRestoreForTests,
  GOING_BACK_REASON,
  goBack,
} from "../commands/historyRestore";
import { registerHistoryWentBack } from "../commands/historyUndoneHost";
import { registerDawCommands } from "../commands/register";
import { activateDocumentScope } from "../document/authorityState";
import { submitHistoryRestore } from "../services/historyRestore";
import {
  canApplyPass12,
  canComment,
  canEditMix,
  canSuggestStructural,
} from "../shareMode";
import { HistoryPreviewBanner } from "../stage/frame/HistoryPreviewBanner";
import { useDawStore } from "../state/dawStore";
import { noteSaveLanded } from "../state/documentSendOrder";
import {
  HISTORY_PREVIEW_PLAY_REASON,
  HISTORY_PREVIEW_REASON,
} from "../state/historyPreviewSlice";
import { DawProvider } from "../state/store";
import { transportAvailability } from "../state/transportAvailability";
import { expectNoA11yViolations } from "../test/a11y";
import { expectTip } from "../test/expectTip";
import { minimalProject } from "../test/fixtures";
import type {
  HistoryEntryId,
  HistoryGroup,
  SavedSnapshotView,
} from "../types/project";
import { ApiError } from "../utils/apiError";
import { HistoryPanel } from "./HistoryPanel";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  loadHistoryDiff: vi.fn(),
  loadHistoryPreview: vi.fn(),
  saveSnapshot: vi.fn(),
  renameSnapshot: vi.fn(),
  deleteSnapshot: vi.fn(),
  undeleteSnapshot: vi.fn(),
}));

vi.mock("../services/historyRestore", () => ({
  submitHistoryRestore: vi.fn(),
}));

const HEAD = "after-2" as HistoryEntryId;

function project(snapshots: SavedSnapshotView[] = []) {
  const groups: HistoryGroup[] = [0, 1, 2].map((i) => ({
    kind: "mutation",
    label: `edit ${i}`,
    title: `edit ${i}`,
    before_index: 2 * i,
    after_index: 2 * i + 1,
    before_id: `before-${i}`,
    after_id: `after-${i}`,
    created_at: new Date(Date.now() - 5 * 60_000).toISOString(),
  }));
  return minimalProject({
    history: {
      cursor: 5,
      head_id: HEAD,
      can_undo: true,
      can_redo: false,
      groups,
      snapshots,
    },
  });
}

const PREVIEW = {
  entry_id: "after-0",
  snapshot_id: null,
  label: "after edit 0",
  operation: null,
  params: {},
  created_at: new Date().toISOString(),
  summary: ["Removed 2 chapters"],
  cleared_undone: 2,
  comments_removed: 3,
  recordings_removed: 1,
  camera_places_kept: 2,
  already_here: false,
  already_here_reason: null,
  view: { chapters: [] } as never,
};

function renderPanel(
  snapshots: SavedSnapshotView[] = [],
  guestMode: string | null = null,
) {
  const view = render(
    <DawProvider
      projectPath="/tmp/p.json"
      initialProject={project(snapshots)}
      {...(guestMode
        ? { guestMode, shareCapabilities: ["edit", "comment"] }
        : {})}
    >
      <HistoryPreviewBanner />
      <HistoryPanel />
    </DawProvider>,
  );
  return view;
}

const rowAt = (container: HTMLElement, index: number) =>
  container.querySelector<HTMLElement>(`[data-history-index="${index}"]`);

describe("History go back", () => {
  beforeEach(() => {
    useDawStore.getState().hydrate("/tmp/p.json", null);
    clearRegisteredCommands();
    registerDawCommands();
    vi.mocked(loadHistoryDiff).mockResolvedValue({
      from_label: "before",
      to_label: "after",
      summary: [],
      diff: {},
    } as never);
    vi.mocked(loadHistoryPreview).mockResolvedValue(PREVIEW);
  });

  afterEach(() => {
    vi.mocked(loadHistoryDiff).mockReset();
    vi.mocked(loadHistoryPreview).mockReset();
    vi.mocked(submitHistoryRestore).mockReset();
    vi.mocked(saveSnapshot).mockReset();
    vi.mocked(deleteSnapshot).mockReset();
    vi.mocked(renameSnapshot).mockReset();
    useDawStore.getState().setHistoryPreview(null);
    _resetHistoryRestoreForTests();
  });

  it("makes every row a native button", () => {
    const { container } = renderPanel();
    const rows = container.querySelectorAll(".history-list .history-row");
    expect(rows.length).toBeGreaterThan(0);
    for (const row of rows) expect(row.tagName).toBe("BUTTON");
  });

  it("previews a pressed row in the banner without changing the project", async () => {
    const { container } = renderPanel();
    fireEvent.click(rowAt(container, 0)!);
    await screen.findByText("2 undone steps will be cleared.");
    expect(vi.mocked(loadHistoryPreview)).toHaveBeenCalledWith("/tmp/p.json", {
      entryId: "after-0",
    });
    expect(screen.getByText(/^Viewing: /)).toBeTruthy();
    expect(
      screen.getByText("3 comments made since then go away until you Undo."),
    ).toBeTruthy();
    expect(
      screen.getByText(
        "1 recording made since then leaves the episode. You can add it again in Record.",
      ),
    ).toBeVisible();
    expect(
      screen.getByText("2 camera files synced since then stay in sync."),
    ).toBeVisible();
    expect(screen.getByText("What's different")).toBeTruthy();
    expect(
      screen.getByRole("button", { name: "Save this point as a snapshot" }),
    ).toBeTruthy();
    expect(vi.mocked(submitHistoryRestore)).not.toHaveBeenCalled();
    await expectNoA11yViolations(container);
  });

  it("opens no preview for the current step, and returns to now while viewing", async () => {
    const { container } = renderPanel();
    fireEvent.click(rowAt(container, 2)!);
    expect(useDawStore.getState().historyPreview).toBeNull();
    expect(vi.mocked(loadHistoryPreview)).not.toHaveBeenCalled();

    fireEvent.click(rowAt(container, 0)!);
    await screen.findByText("Go back to this");
    fireEvent.click(rowAt(container, 2)!);
    expect(useDawStore.getState().historyPreview).toBeNull();
  });

  it("disables editing while viewing an earlier point", async () => {
    const { container } = renderPanel();
    fireEvent.click(rowAt(container, 0)!);
    await screen.findByText("Go back to this");
    await expect(execute("history.undo")).resolves.toEqual({
      status: "disabled",
      reason: HISTORY_PREVIEW_REASON,
    });
  });

  it("goes back with the head seen when the preview opened and offers Undo", async () => {
    vi.mocked(submitHistoryRestore).mockResolvedValue(
      "after-3" as HistoryEntryId,
    );
    const { container } = renderPanel();
    fireEvent.click(rowAt(container, 0)!);
    const goBack = await screen.findByRole("button", {
      name: "Go back to this",
    });
    await waitFor(() => expect(goBack).not.toHaveAttribute("aria-disabled"));
    await act(async () => {
      fireEvent.click(goBack);
    });
    await waitFor(() =>
      expect(vi.mocked(submitHistoryRestore)).toHaveBeenCalled(),
    );
    const [path, target, head] = vi.mocked(submitHistoryRestore).mock.calls[0]!;
    expect([path, target, head]).toEqual([
      "/tmp/p.json",
      { entryId: "after-0" },
      HEAD,
    ]);
    await waitFor(() =>
      expect(useDawStore.getState().historyPreview).toBeNull(),
    );
    const toast = useDawStore.getState().feedbackToast;
    expect(toast?.message).toMatch(/^Went back to "/);
    expect(toast?.undo).toBe("after-3");
  });

  it("tells the went-back listener where it went from and to, once the restore landed", async () => {
    const heard = vi.fn();
    registerHistoryWentBack(heard);
    vi.mocked(submitHistoryRestore).mockResolvedValue(
      "after-3" as HistoryEntryId,
    );
    const { container } = renderPanel();
    await viewRow(container, 0);
    await expect(goBack("/tmp/p.json")).resolves.toEqual({ status: "ok" });
    expect(heard).toHaveBeenCalledTimes(1);
    const [path, went] = heard.mock.calls[0]!;
    expect(path).toBe("/tmp/p.json");
    expect(went).toMatchObject({
      targetEntryId: "after-0",
      fromHead: HEAD,
      newHead: "after-3",
      label: "Edit 0",
    });
    expect(went.history.head_id).toBe(HEAD);
  });

  it("tells nobody when the restore is refused", async () => {
    const heard = vi.fn();
    registerHistoryWentBack(heard);
    vi.mocked(submitHistoryRestore).mockRejectedValue(
      new ApiError("moved", "history_stale", 409),
    );
    const { container } = renderPanel();
    await viewRow(container, 0);
    await goBack("/tmp/p.json");
    expect(heard).not.toHaveBeenCalled();
  });

  it("tells nobody when nothing is being viewed", async () => {
    const heard = vi.fn();
    registerHistoryWentBack(heard);
    await goBack("/tmp/p.json");
    expect(heard).not.toHaveBeenCalled();
  });

  it("returns to now without sending anything", async () => {
    const { container } = renderPanel();
    fireEvent.click(rowAt(container, 1)!);
    const back = await screen.findByRole("button", { name: "Return to now" });
    fireEvent.click(back);
    expect(useDawStore.getState().historyPreview).toBeNull();
    expect(vi.mocked(submitHistoryRestore)).not.toHaveBeenCalled();
    expect(screen.queryByText("Go back to this")).toBeNull();
  });

  it("lists snapshots above the steps and previews one when pressed", async () => {
    const saved: SavedSnapshotView = {
      id: "snap1",
      name: "Before the cuts",
      created_at: new Date().toISOString(),
      author: "host",
      entry_id: "after-1" as HistoryEntryId,
    };
    const { container } = renderPanel([saved]);
    const section = screen.getByRole("region", { name: "Snapshots" });
    expect(
      section.compareDocumentPosition(
        container.querySelector(".history-list")!,
      ) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    expect(container.querySelector(".history-marker")).not.toBeNull();
    fireEvent.click(container.querySelector('[data-snapshot-id="snap1"]')!);
    await screen.findByText("Go back to this");
    expect(vi.mocked(loadHistoryPreview)).toHaveBeenCalledWith("/tmp/p.json", {
      snapshotId: "snap1",
    });
  });

  it("prefills the next free name and refuses a name already used", async () => {
    vi.mocked(saveSnapshot).mockResolvedValue({
      id: "s2",
      name: "Snapshot 2",
      created_at: "",
      author: "host",
      entry_id: HEAD,
    });
    const saved: SavedSnapshotView = {
      id: "snap1",
      name: "Snapshot 1",
      created_at: new Date().toISOString(),
      author: "host",
      entry_id: HEAD,
    };
    renderPanel([saved]);
    fireEvent.click(screen.getByRole("button", { name: "Save a snapshot…" }));
    const input = screen.getByLabelText("Snapshot name");
    expect(input).toHaveValue("Snapshot 2");
    fireEvent.change(input, { target: { value: "snapshot 1" } });
    expect(screen.getByText('Already used. Try "snapshot 1 2".')).toBeTruthy();
    fireEvent.change(input, { target: { value: "Snapshot 2" } });
    await act(async () => {
      fireEvent.submit(input.closest("form")!);
    });
    await waitFor(() =>
      expect(vi.mocked(saveSnapshot)).toHaveBeenCalledWith(
        "/tmp/p.json",
        "Snapshot 2",
        undefined,
      ),
    );
    expect(useDawStore.getState().feedbackToast?.message).toBe(
      'Snapshot "Snapshot 2" saved.',
    );
  });

  it("gives an Editor guest no snapshots, no Save and no preview", () => {
    const saved: SavedSnapshotView = {
      id: "snap1",
      name: "Hidden",
      created_at: new Date().toISOString(),
      author: "host",
      entry_id: HEAD,
    };
    const { container } = renderPanel([saved], "edit");
    expect(screen.queryByText("Hidden")).toBeNull();
    expect(
      screen.queryByRole("button", { name: "Save a snapshot…" }),
    ).toBeNull();
    fireEvent.click(rowAt(container, 0)!);
    expect(useDawStore.getState().historyPreview).toBeNull();
    expect(vi.mocked(loadHistoryPreview)).not.toHaveBeenCalled();
  });
});

const SAVED: SavedSnapshotView = {
  id: "snap1",
  name: "Before the cuts",
  created_at: new Date().toISOString(),
  author: "host",
  entry_id: "after-1" as HistoryEntryId,
};

async function viewRow(container: HTMLElement, index: number) {
  fireEvent.click(rowAt(container, index)!);
  const button = await screen.findByRole("button", { name: "Go back to this" });
  await waitFor(() => expect(button).toBeEnabled());
  return button;
}

function moveHead(head: string) {
  const state = useDawStore.getState();
  const live = state.historyPreviewLive ?? state.project;
  state.setProject({
    ...live!,
    history: { ...live!.history, head_id: head as HistoryEntryId },
  });
}

describe("History preview", () => {
  beforeEach(() => {
    useDawStore.getState().hydrate("/tmp/p.json", null);
    clearRegisteredCommands();
    registerDawCommands();
    vi.mocked(loadHistoryDiff).mockResolvedValue({
      from_label: "before",
      to_label: "after",
      summary: [],
      diff: {},
    } as never);
    vi.mocked(loadHistoryPreview).mockResolvedValue({
      ...PREVIEW,
      view: {
        chapters: [{ id: "then", title: "Then", time: 1 }],
      } as never,
    });
  });

  afterEach(() => {
    vi.mocked(loadHistoryPreview).mockReset();
    vi.mocked(submitHistoryRestore).mockReset();
    vi.mocked(saveSnapshot).mockReset();
    vi.mocked(renameSnapshot).mockReset();
    useDawStore.getState().setHistoryPreview(null);
    useDawStore.setState({ shellBreakpoint: "desktop", openSheet: null });
    _resetHistoryRestoreForTests();
  });

  it("shows the earlier point on the timeline and keeps edits on now", async () => {
    const { container } = renderPanel();
    const live = useDawStore.getState().project!;
    await viewRow(container, 0);
    const state = useDawStore.getState();
    expect(state.project?.chapters).toEqual([
      { id: "then", title: "Then", time: 1 },
    ]);
    expect(state.project?.history).toBe(live.history);
    expect(state.projectEditBasis()).toBe(live);
    act(() => {
      useDawStore.getState().setHistoryPreview(null);
    });
    expect(useDawStore.getState().project).toBe(live);
  });

  it("turns editing off everywhere while viewing and back on after", async () => {
    const { container } = renderPanel();
    expect(canApplyPass12("/tmp/p.json", null, null)).toBe(true);
    await viewRow(container, 0);
    expect(canApplyPass12("/tmp/p.json", null, null)).toBe(false);
    expect(canEditMix("/tmp/p.json", null, null)).toBe(false);
    await expect(
      submitDocumentCommand("/tmp/p.json", "AddChapter" as never, {}),
    ).rejects.toMatchObject({ code: "history_previewing" });
    expect(transportAvailability(useDawStore.getState()).togglePlay).toBe(
      HISTORY_PREVIEW_PLAY_REASON,
    );
    expectTip(
      screen.getByRole("button", { name: "Undo" }),
      HISTORY_PREVIEW_REASON,
    );
    act(() => {
      useDawStore.getState().setHistoryPreview(null);
    });
    expect(canApplyPass12("/tmp/p.json", null, null)).toBe(true);
  });

  it("withholds the suggest and comment permissions while viewing", async () => {
    const { container } = renderPanel();
    // A link with each capability on its own, so "edit" cannot answer for it.
    const granted = () => [
      canSuggestStructural("share:t", "comment", ["suggest"]),
      canComment("share:t", "comment", ["comment"]),
    ];
    expect(granted()).toEqual([true, true]);
    await viewRow(container, 0);
    expect(granted()).toEqual([false, false]);
  });

  it("refuses a mutating command other than Undo and Redo while viewing", async () => {
    const { container } = renderPanel();
    await viewRow(container, 0);
    await expect(
      execute("comment.resolve", { commentId: "c1" }),
    ).resolves.toEqual({
      status: "disabled",
      reason: HISTORY_PREVIEW_REASON,
    });
  });

  it("still sends a replayed document command while viewing", async () => {
    const fetchSpy = vi.fn(
      async () =>
        new Response(JSON.stringify({ detail: "Adjust the fade again." }), {
          status: 409,
          headers: { "X-Sharecut-Error-Code": "clip_fade_changed" },
        }),
    );
    const { container } = renderPanel();
    await viewRow(container, 0);
    vi.stubGlobal("fetch", fetchSpy);
    try {
      await expect(
        submitDocumentCommand(
          "/tmp/p.json",
          "AddChapter" as never,
          {},
          {
            replaying: true,
            command_id: "saved-chapter",
            client_id: "host",
            client_seq: 1,
          },
        ),
      ).rejects.toThrow("Adjust the fade again.");
      expect(fetchSpy).toHaveBeenCalled();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("pauses playback when a preview opens", () => {
    const { container } = renderPanel();
    act(() => useDawStore.getState().setIsPlaying(true));
    fireEvent.click(rowAt(container, 0)!);
    expect(useDawStore.getState().isPlaying).toBe(false);
  });

  it("saves the viewed step as a snapshot", async () => {
    vi.mocked(saveSnapshot).mockResolvedValue({
      id: "s2",
      name: "Rough cut",
      created_at: "",
      author: "host",
      entry_id: "after-0" as HistoryEntryId,
    });
    const { container } = renderPanel();
    await viewRow(container, 0);
    fireEvent.click(
      screen.getByRole("button", { name: "Save this point as a snapshot" }),
    );
    const input = screen.getByLabelText("Snapshot name");
    fireEvent.change(input, { target: { value: "Rough cut" } });
    await act(async () => {
      fireEvent.submit(input.closest("form")!);
    });
    await waitFor(() =>
      expect(vi.mocked(saveSnapshot)).toHaveBeenCalledWith(
        "/tmp/p.json",
        "Rough cut",
        "after-0",
      ),
    );
  });

  it("sends the head this tab's own save left after the preview opened", async () => {
    vi.mocked(submitHistoryRestore).mockResolvedValue(
      "after-4" as HistoryEntryId,
    );
    const { container } = renderPanel();
    const button = await viewRow(container, 0);
    noteSaveLanded(
      "/tmp/p.json",
      "own-save" as HistoryEntryId,
      activateDocumentScope("/tmp/p.json"),
    );
    await act(async () => {
      fireEvent.click(button);
    });
    await waitFor(() =>
      expect(vi.mocked(submitHistoryRestore)).toHaveBeenCalled(),
    );
    expect(vi.mocked(submitHistoryRestore).mock.calls[0]![2]).toBe("own-save");
  });

  it("sends one go back for a double press", async () => {
    let finish: (head: HistoryEntryId) => void = () => {};
    vi.mocked(submitHistoryRestore).mockImplementation(
      () =>
        new Promise<HistoryEntryId>((resolve) => {
          finish = resolve;
        }),
    );
    const { container } = renderPanel();
    await viewRow(container, 0);
    const first = goBack("/tmp/p.json");
    await expect(goBack("/tmp/p.json")).resolves.toEqual({
      status: "disabled",
      reason: GOING_BACK_REASON,
    });
    await waitFor(() =>
      expect(vi.mocked(submitHistoryRestore)).toHaveBeenCalledTimes(1),
    );
    finish("after-4" as HistoryEntryId);
    await expect(first).resolves.toEqual({ status: "ok" });
    expect(useDawStore.getState().feedbackToast?.message).toMatch(/\.$/);
  });

  it("never goes back to a point whose preview failed", async () => {
    vi.mocked(loadHistoryPreview).mockRejectedValue(new Error("gone"));
    const { container } = renderPanel();
    fireEvent.click(rowAt(container, 0)!);
    await screen.findByText("gone");
    await expect(goBack("/tmp/p.json")).resolves.toMatchObject({
      status: "disabled",
      reason: "gone",
    });
    expect(vi.mocked(submitHistoryRestore)).not.toHaveBeenCalled();
  });

  it("says why there is nothing to go back to", async () => {
    const reason =
      "Nothing else changed since this point, and Wide keeps its newer place. " +
      "If that's off, sync it again or set its offset in Video, Cameras.";
    vi.mocked(loadHistoryPreview).mockResolvedValue({
      ...PREVIEW,
      already_here: true,
      already_here_reason: reason,
    });
    const { container } = renderPanel();
    fireEvent.click(rowAt(container, 0)!);
    expect(
      await screen.findByRole("button", {
        name: "Go back to this",
        description: reason,
      }),
    ).toBeGated();
  });

  it("refreshes what is different when the project changes while viewing", async () => {
    const { container } = renderPanel();
    await viewRow(container, 0);
    expect(vi.mocked(loadHistoryPreview)).toHaveBeenCalledTimes(1);
    act(() => moveHead("peer-edit"));
    expect(screen.getByRole("button", { name: "Go back to this" })).toBeGated();
    await waitFor(() =>
      expect(useDawStore.getState().historyPreview?.headAtOpen).toBe(
        "peer-edit",
      ),
    );
    expect(vi.mocked(loadHistoryPreview)).toHaveBeenCalledTimes(2);
  });

  it("goes back from a snapshot's menu only through the banner", async () => {
    const { container } = renderPanel([SAVED]);
    fireEvent.click(
      screen.getByRole("button", { name: "More actions for Before the cuts" }),
    );
    fireEvent.click(
      await screen.findByRole("menuitem", { name: "Go back to this…" }),
    );
    await screen.findByRole("button", { name: "Go back to this" });
    expect(useDawStore.getState().historyPreview?.target).toEqual({
      snapshotId: "snap1",
    });
    expect(vi.mocked(submitHistoryRestore)).not.toHaveBeenCalled();
    expect(
      container.querySelector('[data-snapshot-id="snap1"]'),
    ).not.toBeNull();
    expect(
      screen.getByRole("button", { name: /save/i, description: /already/i }),
    ).toBeGated();
  });

  it("closes the phone sheet into the banner", async () => {
    useDawStore.setState({ shellBreakpoint: "phone", openSheet: "history" });
    const { container } = renderPanel();
    fireEvent.click(rowAt(container, 0)!);
    expect(useDawStore.getState().openSheet).toBeNull();
    expect(useDawStore.getState().historyPreview).not.toBeNull();
  });

  it("keeps the typed name when saving a snapshot fails", async () => {
    vi.mocked(saveSnapshot).mockRejectedValue(new Error("network down"));
    renderPanel();
    fireEvent.click(screen.getByRole("button", { name: "Save a snapshot…" }));
    const input = screen.getByLabelText("Snapshot name");
    fireEvent.change(input, { target: { value: "Rough cut" } });
    await act(async () => {
      fireEvent.submit(input.closest("form")!);
    });
    await screen.findByText("network down");
    expect(screen.getByLabelText("Snapshot name")).toHaveValue("Rough cut");
  });

  it("keeps the typed name when a rename fails", async () => {
    vi.mocked(renameSnapshot).mockRejectedValue(new Error("network down"));
    renderPanel([SAVED]);
    fireEvent.click(
      screen.getByRole("button", { name: "More actions for Before the cuts" }),
    );
    fireEvent.click(await screen.findByRole("menuitem", { name: "Rename" }));
    const input = screen.getByLabelText("Snapshot name");
    fireEvent.change(input, { target: { value: "Final cut" } });
    await act(async () => {
      fireEvent.submit(input.closest("form")!);
    });
    await screen.findByText("network down");
    expect(screen.getByLabelText("Snapshot name")).toHaveValue("Final cut");
  });

  it("returns to now with Escape when the sheet is closed", async () => {
    const { container } = renderPanel();
    await viewRow(container, 0);
    await act(async () => {
      await execute("history.returnToNow");
    });
    expect(useDawStore.getState().historyPreview).toBeNull();
  });
});
