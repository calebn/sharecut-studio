import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  loadSegmentDrift,
  loadSegments,
  type SegmentDriftRow,
  type SegmentListRow,
} from "../../api";
import { announceLibraryChanged } from "../../segments/libraryChanged";
import { useDawStore } from "../../state/dawStore";
import { deferred } from "../../test/deferred";
import { minimalProject } from "../../test/fixtures";
import { parseHistoryEntryId } from "../../types/project";
import { FrameAlerts } from "./FrameAlerts";
import { SegmentDriftNotice } from "./SegmentDriftNotice";

vi.mock("../../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api")>()),
  loadSegmentDrift: vi.fn(),
  loadSegments: vi.fn(),
}));

const PATH = "/tmp/episode.sharecut";
const row: SegmentDriftRow = {
  ref: { segment_id: "intro-1", version: 1, content_sha256: "a".repeat(64) },
  state: "newer",
  library_version: 2,
  clips: ["clip-1"],
};
const library = (version = 2) =>
  [{ id: "intro-1", name: "Cold open", version }] as SegmentListRow[];
const title = "Cold open has a newer version";

function open(path = PATH, epoch = 1, clipCount = 1) {
  useDawStore.setState({
    projectPath: path,
    projectEpoch: epoch,
    guestMode: null,
    project: minimalProject({ clips: { tracks: {}, clip_count: clipCount } }),
  });
}

function mount(guestShare = false) {
  return render(
    <FrameAlerts>
      <SegmentDriftNotice guestShare={guestShare} />
    </FrameAlerts>,
  );
}

beforeEach(() => {
  vi.resetAllMocks();
  open();
  vi.mocked(loadSegmentDrift).mockResolvedValue([row]);
  vi.mocked(loadSegments).mockResolvedValue(library());
});

describe("SegmentDriftNotice", () => {
  it("names a newer library segment and keeps the inserted audio with no project change", async () => {
    const project = useDawStore.getState().project;
    mount();
    expect(await screen.findByText(title)).toBeTruthy();
    expect(
      screen.getByText("This episode keeps its inserted audio."),
    ).toBeTruthy();
    await userEvent.click(
      screen.getByRole("button", { name: "Keep current audio" }),
    );
    expect(screen.queryByText(title)).toBeNull();
    expect(useDawStore.getState().project).toBe(project);
    act(() => announceLibraryChanged());
    await waitFor(() => expect(loadSegmentDrift).toHaveBeenCalledTimes(2));
    expect(screen.queryByText(title)).toBeNull();
    vi.mocked(loadSegmentDrift).mockResolvedValue([
      { ...row, library_version: 3 },
    ]);
    vi.mocked(loadSegments).mockResolvedValue(library(3));
    act(() => announceLibraryChanged());
    expect(await screen.findByText(title)).toBeTruthy();
  });

  it("keeps each acknowledged version dismissed when other segments appear or leave", async () => {
    const other: SegmentDriftRow = {
      ...row,
      ref: { ...row.ref, segment_id: "outro-2" },
      clips: ["clip-2"],
    };
    const both = [
      ...library(),
      { id: "outro-2", name: "Sign off", version: 2 },
    ] as SegmentListRow[];
    mount();
    expect(await screen.findByText(title)).toBeTruthy();
    await userEvent.click(
      screen.getByRole("button", { name: "Keep current audio" }),
    );
    vi.mocked(loadSegmentDrift).mockResolvedValue([row, other]);
    vi.mocked(loadSegments).mockResolvedValue(both);
    act(() => announceLibraryChanged());
    expect(
      await screen.findByText("Sign off has a newer version"),
    ).toBeTruthy();
    expect(screen.queryByText(title)).toBeNull();
    await userEvent.click(
      screen.getByRole("button", { name: "Keep current audio" }),
    );
    vi.mocked(loadSegmentDrift).mockResolvedValue([row]);
    vi.mocked(loadSegments).mockResolvedValue(library());
    act(() => announceLibraryChanged());
    await waitFor(() => expect(loadSegments).toHaveBeenCalledTimes(3));
    expect(screen.queryByText(title)).toBeNull();
    act(() => open(PATH, 2));
    expect(await screen.findByText(title)).toBeTruthy();
  });

  it("does not report current, changed, missing or damaged as newer", async () => {
    vi.mocked(loadSegmentDrift).mockResolvedValue(
      (["current", "changed", "missing", "damaged"] as const).map((state) => ({
        ...row,
        state,
      })),
    );
    mount();
    await waitFor(() => expect(loadSegmentDrift).toHaveBeenCalledOnce());
    expect(loadSegments).not.toHaveBeenCalled();
    expect(screen.queryByText(title)).toBeNull();
  });

  it("does not claim a newer name when the library changed during the read", async () => {
    vi.mocked(loadSegments).mockResolvedValue(library(3));
    mount();
    await waitFor(() => expect(loadSegments).toHaveBeenCalledOnce());
    expect(screen.queryByText(title)).toBeNull();
  });

  it("deduplicates refs to the same segment", async () => {
    vi.mocked(loadSegmentDrift).mockResolvedValue([
      row,
      { ...row, ref: { ...row.ref, version: 2 } },
    ]);
    mount();
    expect(await screen.findByText(title)).toBeTruthy();
  });

  it("aborts an obsolete request and hides a prior notice on switching projects", async () => {
    const pending = deferred<SegmentDriftRow[]>();
    vi.mocked(loadSegmentDrift)
      .mockReturnValueOnce(pending.promise)
      .mockResolvedValueOnce([]);
    mount();
    await waitFor(() => expect(loadSegmentDrift).toHaveBeenCalledOnce());
    const signal = vi.mocked(loadSegmentDrift).mock.calls[0]?.[1];
    act(() => open("/tmp/second.sharecut", 2));
    await waitFor(() => expect(loadSegmentDrift).toHaveBeenCalledTimes(2));
    expect(signal?.aborted).toBe(true);
    await act(async () => pending.resolve([row]));
    expect(screen.queryByText(title)).toBeNull();
    expect(loadSegments).not.toHaveBeenCalled();
    act(() => open(PATH, 3));
    expect(await screen.findByText(title)).toBeTruthy();
    act(() => open("/tmp/empty.sharecut", 4, 0));
    expect(screen.queryByText(title)).toBeNull();
  });

  it("never requests the report for a guest or an empty project", async () => {
    const view = mount(true);
    expect(loadSegmentDrift).not.toHaveBeenCalled();
    act(() => open(PATH, 1, 0));
    view.rerender(
      <FrameAlerts>
        <SegmentDriftNotice guestShare={false} />
      </FrameAlerts>,
    );
    expect(loadSegmentDrift).not.toHaveBeenCalled();
  });

  it("refreshes after a saved edit or closing the library", async () => {
    mount();
    expect(await screen.findByText(title)).toBeTruthy();
    vi.mocked(loadSegmentDrift).mockResolvedValue([]);
    act(() => {
      const project = useDawStore.getState().project;
      const head = parseHistoryEntryId("edited");
      if (!project || !head)
        throw new Error("Expected current project and head");
      useDawStore.setState({
        project: { ...project, history: { ...project.history, head_id: head } },
      });
    });
    await waitFor(() => expect(loadSegmentDrift).toHaveBeenCalledTimes(2));
    expect(screen.queryByText(title)).toBeNull();
    act(() => useDawStore.getState().setSegmentLibraryOpen(true));
    await waitFor(() => expect(loadSegmentDrift).toHaveBeenCalledTimes(3));
    vi.mocked(loadSegmentDrift).mockResolvedValue([row]);
    act(() => useDawStore.getState().setSegmentLibraryOpen(false));
    expect(await screen.findByText(title)).toBeTruthy();
  });

  it("removes a previous notice when refreshing fails", async () => {
    mount();
    expect(await screen.findByText(title)).toBeTruthy();
    vi.mocked(loadSegmentDrift).mockRejectedValue(new Error("not available"));
    act(() => announceLibraryChanged());
    await waitFor(() => expect(loadSegmentDrift).toHaveBeenCalledTimes(2));
    expect(screen.queryByText(title)).toBeNull();
  });
});
