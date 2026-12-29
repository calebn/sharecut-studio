import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { StrictMode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "../../api";
import { selectionAnchor } from "../../commands/timelineReveal";
import { insertPreview, LIBRARY } from "../../segments/fixtures";
import { useDawStore } from "../../state/dawStore";
import { editFixtureProject } from "../../test/actionBarFixtures";
import { stubViewportShell } from "../../test/viewportShell";
import { ApiError } from "../../utils/apiError";
import { InsertSegmentHost } from "./InsertSegmentHost";

vi.mock("../../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api")>()),
  loadSegments: vi.fn(),
  previewSegmentInsert: vi.fn(),
  insertSegment: vi.fn(),
}));

const APPLIED = {
  operation: "insert_segment" as const,
  affected_tracks: [],
  clip_count: 1,
  timeline_duration_sec: 622,
  segment_id: "intro-9f3a",
  segment_version: 1,
  at: 0,
  duration_sec: 22,
  tracks: {},
};

beforeEach(() => {
  vi.mocked(api.loadSegments).mockReset().mockResolvedValue(LIBRARY);
  vi.mocked(api.previewSegmentInsert)
    .mockReset()
    .mockImplementation((_path, request) =>
      Promise.resolve(insertPreview({ segment_id: request.segment_id })),
    );
  vi.mocked(api.insertSegment).mockReset();
  stubViewportShell("phone");
  useDawStore.setState({
    project: editFixtureProject(),
    projectPath: "/tmp/episode",
    playheadSec: 7.25,
    feedbackToast: null,
  });
  useDawStore.getState().setInsertSegmentOpen(false);
});

afterEach(() => {
  selectionAnchor.clear();
  document.getElementById("test-anchor")?.remove();
  vi.unstubAllGlobals();
});

const open = () => act(() => useDawStore.getState().setInsertSegmentOpen(true));

const pickIntro = async () => {
  await userEvent.click(
    await screen.findByRole("radio", { name: /Cold open/ }),
  );
  await screen.findByText(/Preview, from the saved episode/);
};

describe("InsertSegmentHost", () => {
  it("renders nothing until opened", () => {
    render(<InsertSegmentHost />);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(api.loadSegments).not.toHaveBeenCalled();
  });

  it("previews, inserts at the start and toasts with Undo on a phone", async () => {
    vi.mocked(api.insertSegment).mockResolvedValue({
      queued: false,
      applied: APPLIED,
      historyHead: "h-9" as never,
    });
    render(<InsertSegmentHost />);
    open();
    await pickIntro();
    expect(api.previewSegmentInsert).toHaveBeenLastCalledWith(
      "/tmp/episode",
      { segment_id: "intro-9f3a", at: "start" },
      expect.any(AbortSignal),
    );
    await userEvent.click(screen.getByRole("button", { name: "Insert" }));
    await waitFor(() =>
      expect(useDawStore.getState().chrome.insertSegmentOpen).toBe(false),
    );
    expect(api.insertSegment).toHaveBeenCalledWith(
      "/tmp/episode",
      {
        segment_id: "intro-9f3a",
        at: "start",
        version: 1,
        expected_revision: "tl-0123456789abcdef",
      },
      {
        command_id: expect.any(String),
        refusalInline: "segment_timeline_changed",
      },
    );
    const toast = useDawStore.getState().feedbackToast;
    expect(toast?.message).toBe("Inserted Cold open: 0:22 at 0:00");
    expect(toast?.undo).toBe("h-9");
  });

  it.each([
    {
      applied: { ...APPLIED, chapter_added: "Actual welcome" },
      message:
        "Inserted Cold open: 0:22 at 0:00. Added the chapter Actual welcome at 0:00",
    },
    {
      applied: {
        ...APPLIED,
        chapter_skipped:
          "Cold open gets no chapter. Topic already starts at 0:00",
      },
      message:
        "Inserted Cold open: 0:22 at 0:00. Cold open gets no chapter. Topic already starts at 0:00",
    },
    { applied: APPLIED, message: "Inserted Cold open: 0:22 at 0:00" },
  ])(
    "reports the acknowledged chapter outcome, not the preview: $message",
    async ({ applied, message }) => {
      vi.mocked(api.previewSegmentInsert).mockResolvedValue(
        insertPreview({ chapter_added: "Preview welcome", at: 0 }),
      );
      vi.mocked(api.insertSegment).mockResolvedValue({
        queued: false,
        applied,
        historyHead: "h-9" as never,
      });
      render(<InsertSegmentHost />);
      open();
      await pickIntro();
      expect(
        await screen.findByText("Adds the chapter Preview welcome at 0:00."),
      ).toBeVisible();
      await userEvent.click(screen.getByRole("button", { name: "Insert" }));
      await waitFor(() =>
        expect(useDawStore.getState().chrome.insertSegmentOpen).toBe(false),
      );
      const toast = useDawStore.getState().feedbackToast;
      expect(toast?.message).toBe(message);
      expect(toast?.undo).toBe("h-9");
    },
  );

  it("toasts the reply's time and length, not the preview's", async () => {
    vi.mocked(api.insertSegment).mockResolvedValue({
      queued: false,
      applied: { ...APPLIED, at: 65, duration_sec: 31 },
      historyHead: "h-9" as never,
    });
    render(<InsertSegmentHost />);
    open();
    await pickIntro();
    await userEvent.click(screen.getByRole("button", { name: "Insert" }));
    await waitFor(() =>
      expect(useDawStore.getState().chrome.insertSegmentOpen).toBe(false),
    );
    expect(useDawStore.getState().feedbackToast?.message).toBe(
      "Inserted Cold open: 0:31 at 1:05",
    );
  });

  it("says an own-lane insert went over the episode, with Undo", async () => {
    vi.mocked(api.insertSegment).mockResolvedValue({
      queued: false,
      applied: { ...APPLIED, placement: "own_lane" },
      historyHead: "h-10" as never,
    });
    render(<InsertSegmentHost />);
    open();
    await pickIntro();
    await userEvent.click(
      screen.getByRole("radio", { name: /Play over the episode/ }),
    );
    await screen.findByText(/on a new track/);
    await userEvent.click(screen.getByRole("button", { name: "Insert" }));
    await waitFor(() =>
      expect(useDawStore.getState().chrome.insertSegmentOpen).toBe(false),
    );
    expect(api.insertSegment).toHaveBeenCalledWith(
      "/tmp/episode",
      {
        segment_id: "intro-9f3a",
        at: "start",
        version: 1,
        expected_revision: "tl-0123456789abcdef",
        placement: "own_lane",
      },
      {
        command_id: expect.any(String),
        refusalInline: "segment_timeline_changed",
      },
    );
    const toast = useDawStore.getState().feedbackToast;
    expect(toast?.message).toBe(
      "Inserted Cold open over the episode: 0:22 at 0:00",
    );
    expect(toast?.undo).toBe("h-10");
  });

  it("offers no Undo when the reply has no history head", async () => {
    vi.mocked(api.insertSegment).mockResolvedValue({
      queued: false,
      applied: APPLIED,
      historyHead: null,
    });
    render(<InsertSegmentHost />);
    open();
    await pickIntro();
    await userEvent.click(screen.getByRole("button", { name: "Insert" }));
    await waitFor(() =>
      expect(useDawStore.getState().chrome.insertSegmentOpen).toBe(false),
    );
    const toast = useDawStore.getState().feedbackToast;
    expect(toast?.message).toBe("Inserted Cold open: 0:22 at 0:00");
    expect(toast?.undo).toBeFalsy();
  });

  it("says a queued insert waits for a reconnect, with no Undo and no move claim", async () => {
    vi.mocked(api.previewSegmentInsert).mockResolvedValue(
      insertPreview({ chapter_added: "Preview welcome", at: 0 }),
    );
    vi.mocked(api.insertSegment).mockResolvedValue({
      queued: true,
      historyHead: null,
    });
    render(<InsertSegmentHost />);
    open();
    await pickIntro();
    expect(
      await screen.findByText("Adds the chapter Preview welcome at 0:00."),
    ).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "Insert" }));
    await waitFor(() =>
      expect(useDawStore.getState().chrome.insertSegmentOpen).toBe(false),
    );
    const toast = useDawStore.getState().feedbackToast;
    expect(toast?.message).toBe(
      "Insert of Cold open queued. Reconnect to send it.",
    );
    expect(toast?.undo).toBeFalsy();
    expect(toast?.message).not.toMatch(/moved|inserted|added the chapter/i);
  });

  it("keeps the card open and explains a refusal", async () => {
    vi.mocked(api.insertSegment).mockRejectedValue(
      new ApiError("x", "segment_hash_mismatch", 409),
    );
    render(<InsertSegmentHost />);
    open();
    await pickIntro();
    await userEvent.click(screen.getByRole("button", { name: "Insert" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /changed since it was saved/,
    );
    expect(useDawStore.getState().chrome.insertSegmentOpen).toBe(true);
    expect(useDawStore.getState().feedbackToast).toBeNull();
  });

  it("forwards the same command_id when retrying a non-refusal insert failure", async () => {
    vi.mocked(api.insertSegment)
      .mockRejectedValueOnce(new Error("boom"))
      .mockResolvedValueOnce({
        queued: false,
        applied: APPLIED,
        historyHead: "h-11" as never,
      });
    render(<InsertSegmentHost />);
    open();
    await pickIntro();
    await userEvent.click(screen.getByRole("button", { name: "Insert" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "That did not insert. Try again.",
    );
    await userEvent.click(screen.getByRole("button", { name: "Insert" }));
    await waitFor(() =>
      expect(useDawStore.getState().chrome.insertSegmentOpen).toBe(false),
    );
    const firstId = vi.mocked(api.insertSegment).mock.calls[0]?.[2]?.command_id;
    const secondId = vi.mocked(api.insertSegment).mock.calls[1]?.[2]
      ?.command_id;
    expect(firstId).toEqual(expect.any(String));
    expect(secondId).toBe(firstId);
  });

  describe("a result that arrives after the card was abandoned", () => {
    const REFUSAL = new ApiError("x", "segment_hash_mismatch", 409);
    const startInsert = async (strict = false) => {
      let resolve: (
        value: Awaited<ReturnType<typeof api.insertSegment>>,
      ) => void = () => {};
      let reject: (error: unknown) => void = () => {};
      vi.mocked(api.insertSegment).mockReturnValue(
        new Promise((res, rej) => {
          resolve = res;
          reject = rej;
        }),
      );
      render(
        strict ? (
          <StrictMode>
            <InsertSegmentHost />
          </StrictMode>
        ) : (
          <InsertSegmentHost />
        ),
      );
      open();
      await pickIntro();
      await userEvent.click(screen.getByRole("button", { name: "Insert" }));
      await waitFor(() => expect(api.insertSegment).toHaveBeenCalledTimes(1));
      return { resolve, reject };
    };
    const switchTo = async (path: string) => {
      act(() => useDawStore.setState({ projectPath: path }));
      await waitFor(() =>
        expect(useDawStore.getState().chrome.insertSegmentOpen).toBe(false),
      );
    };
    const resolved = {
      queued: false as const,
      applied: APPLIED,
      historyHead: "h-old" as never,
    };
    const toast = () => useDawStore.getState().feedbackToast;
    const isOpen = () => useDawStore.getState().chrome.insertSegmentOpen;

    it("keeps a reopened card open and shows no alert in it when the old insert is refused", async () => {
      const { reject } = await startInsert();
      await switchTo("/tmp/other");
      open();
      await screen.findByRole("radio", { name: /Cold open/ });
      await act(async () => reject(REFUSAL));
      expect(isOpen()).toBe(true);
      expect(screen.queryByRole("alert")).toBeNull();
      expect(toast()?.message).toBe(
        "Cold open was not inserted into Test Episode.",
      );
      expect(toast()?.tone).toBe("error");
    });

    it("keeps a reopened card open and toasts without Undo when the old insert succeeds", async () => {
      const { resolve } = await startInsert();
      await switchTo("/tmp/other");
      open();
      await screen.findByRole("radio", { name: /Cold open/ });
      await act(async () => resolve(resolved));
      expect(isOpen()).toBe(true);
      expect(toast()?.message).toBe(
        "Cold open was inserted into Test Episode.",
      );
      expect(toast()?.undo).toBeFalsy();
    });

    it("names a refusal after a switch without recovery text", async () => {
      const { reject } = await startInsert();
      await switchTo("/tmp/other");
      expect(toast()).toBeNull();
      await act(async () => reject(REFUSAL));
      expect(toast()?.message).toBe(
        "Cold open was not inserted into Test Episode.",
      );
      expect(toast()?.tone).toBe("error");
    });

    it("says a plain error after a switch may have inserted", async () => {
      const { reject } = await startInsert();
      await switchTo("/tmp/other");
      await act(async () => reject(new Error("boom")));
      expect(toast()?.message).toBe(
        "Cold open may not have been inserted into Test Episode; check that episode.",
      );
      expect(toast()?.tone).toBe("error");
    });

    it("toasts a success after a switch with no Undo", async () => {
      const { resolve } = await startInsert();
      await switchTo("/tmp/other");
      await act(async () => resolve(resolved));
      expect(toast()?.message).toBe(
        "Cold open was inserted into Test Episode.",
      );
      expect(toast()?.undo).toBeFalsy();
    });

    it("falls back to the episode you left when the episode has no title", async () => {
      const unnamed = editFixtureProject();
      unnamed.meta.name = "   ";
      useDawStore.setState({ project: unnamed });
      const { resolve } = await startInsert();
      await switchTo("/tmp/other");
      await act(async () => resolve(resolved));
      expect(toast()?.message).toBe(
        "Cold open was inserted into the episode you left.",
      );
      expect(toast()?.undo).toBeFalsy();
    });

    it("toasts a queued insert for the episode you left after a switch", async () => {
      const { resolve } = await startInsert();
      await switchTo("/tmp/other");
      await act(async () => resolve({ queued: true, historyHead: null }));
      expect(toast()?.message).toBe(
        "Insert of Cold open queued for Test Episode. Reconnect to send it.",
      );
      expect(toast()?.undo).toBeFalsy();
      expect(toast()?.tone).not.toBe("error");
    });

    it("shows the normal episode toast with Undo when returning to the same episode before success", async () => {
      const { resolve } = await startInsert();
      await switchTo("/tmp/other");
      act(() => useDawStore.setState({ projectPath: "/tmp/episode" }));
      await act(async () => resolve(resolved));
      expect(toast()?.message).toBe("Inserted Cold open: 0:22 at 0:00");
      expect(toast()?.undo).toBe("h-old");
    });

    it("shows the normal queued toast when returning to the same episode before queued settles", async () => {
      const { resolve } = await startInsert();
      await switchTo("/tmp/other");
      act(() => useDawStore.setState({ projectPath: "/tmp/episode" }));
      await act(async () => resolve({ queued: true, historyHead: null }));
      expect(toast()?.message).toBe(
        "Insert of Cold open queued. Reconnect to send it.",
      );
      expect(toast()?.undo).toBeFalsy();
    });

    it("toasts the error when returning to the same episode after the card closed", async () => {
      const { reject } = await startInsert();
      await switchTo("/tmp/other");
      act(() => useDawStore.setState({ projectPath: "/tmp/episode" }));
      await act(async () => reject(REFUSAL));
      expect(toast()?.message).toBe(
        "The audio of that segment has changed since it was saved. Save it again, then insert.",
      );
      expect(toast()?.tone).toBe("error");
    });

    it("keeps the failure inline with no toast while the card is still open", async () => {
      const { reject } = await startInsert();
      await act(async () => reject(REFUSAL));
      expect(await screen.findByRole("alert")).toHaveTextContent(
        /changed since it was saved/,
      );
      expect(isOpen()).toBe(true);
      expect(toast()).toBeNull();
    });

    it("keeps the failure inline with no toast under StrictMode", async () => {
      const { reject } = await startInsert(true);
      await act(async () => reject(REFUSAL));
      expect(await screen.findByRole("alert")).toHaveTextContent(
        /changed since it was saved/,
      );
      expect(isOpen()).toBe(true);
      expect(toast()).toBeNull();
    });

    it("toasts once after a switch under StrictMode", async () => {
      const { reject } = await startInsert(true);
      await switchTo("/tmp/other");
      await act(async () => reject(REFUSAL));
      expect(toast()?.message).toBe(
        "Cold open was not inserted into Test Episode.",
      );
    });

    it("keeps a reopened card open after a success under StrictMode", async () => {
      const { resolve } = await startInsert(true);
      await switchTo("/tmp/other");
      open();
      await screen.findByRole("radio", { name: /Cold open/ });
      await act(async () => resolve(resolved));
      expect(isOpen()).toBe(true);
      expect(toast()?.undo).toBeFalsy();
    });
  });

  it("holds the playhead the card opened with", async () => {
    vi.mocked(api.insertSegment).mockResolvedValue({
      queued: false,
      applied: APPLIED,
      historyHead: null,
    });
    render(<InsertSegmentHost />);
    open();
    await userEvent.click(
      await screen.findByRole("radio", { name: /Acme sponsor read/ }),
    );
    await screen.findByText(/Preview, from the saved episode/);
    act(() => useDawStore.setState({ playheadSec: 300 }));
    await userEvent.click(screen.getByRole("button", { name: "Insert" }));
    await waitFor(() => expect(api.insertSegment).toHaveBeenCalledTimes(1));
    expect(api.insertSegment).toHaveBeenCalledWith(
      "/tmp/episode",
      {
        segment_id: "sponsor-21bc",
        at: 7.25,
        version: 1,
        expected_revision: "tl-0123456789abcdef",
      },
      {
        command_id: expect.any(String),
        refusalInline: "segment_timeline_changed",
      },
    );
  });

  it("closes when the project changes under it", async () => {
    render(<InsertSegmentHost />);
    open();
    await screen.findByRole("radio", { name: /Acme sponsor read/ });
    act(() => useDawStore.setState({ projectPath: "/tmp/other" }));
    await waitFor(() =>
      expect(useDawStore.getState().chrome.insertSegmentOpen).toBe(false),
    );
  });

  it("opens as an anchored dialog on desktop when there is an anchor", async () => {
    stubViewportShell("desktop");
    const el = document.createElement("div");
    el.id = "test-anchor";
    document.body.append(el);
    selectionAnchor.set({ current: el });
    render(<InsertSegmentHost />);
    open();
    const dialog = await screen.findByRole("dialog", {
      name: "Insert segment",
    });
    expect(dialog.closest(".ui-dialog-root--anchored")).not.toBeNull();
    expect(document.querySelector(".bottom-sheet")).toBeNull();
  });

  it("falls back to the bottom sheet on desktop when nothing can anchor it", async () => {
    stubViewportShell("desktop");
    render(<InsertSegmentHost />);
    open();
    await screen.findByRole("radio", { name: /Cold open/ });
    expect(document.querySelector(".ui-dialog-root--anchored")).toBeNull();
    expect(document.querySelector(".bottom-sheet")).not.toBeNull();
  });

  it("shows an empty library in plain words", async () => {
    vi.mocked(api.loadSegments).mockResolvedValue([]);
    render(<InsertSegmentHost />);
    open();
    expect(
      await screen.findByText(
        /Your library is empty\. Save clips as a segment/,
      ),
    ).toBeVisible();
  });
});
