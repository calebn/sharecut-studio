import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const listed = vi.hoisted(() => ({
  list: vi.fn(),
  start: vi.fn(),
  failed: vi.fn(),
  addChapter: vi.fn(),
  setDeliverSkip: vi.fn(),
}));
vi.mock("../../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api")>()),
  readGuestExportedFiles: listed.list,
  startGuestExport: listed.start,
  guestExportFailed: listed.failed,
  addChapter: listed.addChapter,
  setDeliverSkip: listed.setDeliverSkip,
}));
const waiting = vi.hoisted(() => ({ count: 0, broken: false }));
vi.mock("../../services/offlineQueue/offlineStore", async (original) => ({
  ...(await original<
    typeof import("../../services/offlineQueue/offlineStore")
  >()),
  loadGuestAttention: async () => {
    if (waiting.broken) throw new DOMException("No store.", "UnknownError");
    return {
      pending: waiting.count,
      conflicts: [],
      queuedCommandIds: [],
    };
  },
}));
vi.mock("../../stages/deliver/useFeed", async () => {
  const { READY } = await import("../../stages/deliver/feedFixture");
  return {
    useFeed: () => ({
      load: "ready" as const,
      served: { view: READY, itemXml: "<item/>" },
      request: undefined,
      problem: null,
      act: vi.fn(),
      refresh: vi.fn(),
      dismissProblem: vi.fn(),
    }),
  };
});

import { EditorCutTotal } from "../../hooks/useEditorCutTotal";
import { shareProjectKey } from "../../shareMode";
import { resetDeliverView } from "../../stages/deliver/deliverWideFixture";
import { useDawStore } from "../../state/dawStore";
import { minimalProject, sampleTrack } from "../../test/fixtures";
import { stubViewportShell } from "../../test/viewportShell";
import { ApiError } from "../../utils/apiError";
import { rememberSharingPaused } from "../../utils/pausedShares";
import { GuestDeliver } from "./GuestDeliver";

const FILES = [
  {
    id: "ep.mp3",
    name: "ep.mp3",
    kind: "audio",
    label: "Listening file",
    bytes: 5_000_000,
    current: true,
  },
  {
    id: "ep.srt",
    name: "ep.srt",
    kind: "transcript",
    label: "Captions",
    bytes: 900,
    current: true,
  },
  {
    id: "ep.chapters.json",
    name: "ep.chapters.json",
    kind: "chapters",
    label: "Chapters",
    bytes: 300,
    current: true,
  },
];

const ARCHIVE = { name: "ep-export.zip", count: 3, bytes: 5_000_300 };

function asGuest(
  guestMode: "edit" | "comment" | "view",
  chapters: { time: number; title: string }[] = [{ time: 10, title: "Intro" }],
) {
  useDawStore.getState().hydrate(
    shareProjectKey("tok123"),
    minimalProject({
      tracks: [sampleTrack()],
      timeline_duration_sec: 120,
      chapters,
      render_status: {
        needs_rerender: false,
        premix: { exists: true, stale_vs_stems: false, stale_vs_mix: false },
      } as never,
    }),
  );
  useDawStore.setState({ stage: "deliver", guestMode });
}

beforeEach(() => {
  waiting.count = 0;
  waiting.broken = false;
  localStorage.clear();
  resetDeliverView();
  stubViewportShell("desktop");
  listed.list.mockReset().mockResolvedValue({
    inventory: { files: FILES, archive: ARCHIVE },
    revision: "first",
    exporting: false,
    guestRender: true,
  });
  listed.start.mockReset().mockResolvedValue(undefined);
  listed.failed.mockReset().mockResolvedValue(false);
  listed.addChapter.mockReset().mockResolvedValue(null);
  listed.setDeliverSkip.mockReset().mockResolvedValue("h-skip");
});

afterEach(() => {
  useDawStore.setState({ guestMode: null });
});

describe("GuestDeliver Editor layout and files", () => {
  it("closes with the reason while the host has paused updates, and opens on Resume", async () => {
    asGuest("edit");
    rememberSharingPaused("tok123", true);
    render(<GuestDeliver />);
    expect(screen.getByText("The host has paused updates")).toBeTruthy();
    expect(listed.list).not.toHaveBeenCalled();
    act(() => rememberSharingPaused("tok123", false));
    await waitFor(() => expect(listed.list).toHaveBeenCalled());
    expect(screen.queryByText("The host has paused updates")).toBeNull();
  });

  it("shows Editor the Deliver layout with Episode file, Chapters, Show notes and feed, and 4 Readiness checks (no Listen link or Clips)", async () => {
    asGuest("edit");
    render(<GuestDeliver />);

    expect(
      await screen.findByRole("heading", { name: "Episode file" }),
    ).toBeInTheDocument();
    expect(screen.getByText("Ready to export")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /^Episode file/ }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /^Chapters/ }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /^Show notes and feed/ }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Listen link/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /^Clips/ })).toBeNull();

    const mp3 = await screen.findByRole("link", { name: /^Download ep\.mp3/ });
    expect(mp3.getAttribute("href")).toMatch(
      /\/api\/review\/tok123\/daw\/export\/files\/ep\.mp3$/,
    );
    expect(screen.queryByRole("button", { name: /^Reveal/ })).toBeNull();
    const all = screen.getByRole("link", { name: /^Download all 3 files/ });
    expect(all.getAttribute("href")).toMatch(
      /\/api\/review\/tok123\/daw\/export\/archive$/,
    );
    expect(all).toHaveClass("primary");
    expect(all).toHaveTextContent("Download all");
    expect(all.getAttribute("href")).not.toContain("ticket");
    expect(screen.queryByRole("combobox", { name: "DAW format" })).toBeNull();
  });

  it("lets an Editor open Chapters from the rail and add a chapter", async () => {
    asGuest("edit");
    render(<GuestDeliver />);
    await userEvent.click(
      await screen.findByRole("button", { name: /^Chapters/ }),
    );
    expect(
      await screen.findByRole("heading", { name: "Chapters" }),
    ).toBeInTheDocument();
    await userEvent.click(
      screen.getByRole("button", { name: "Add at playhead" }),
    );
    expect(listed.addChapter).toHaveBeenCalledOnce();
  });

  it("keeps a chapter title an Editor is typing when someone else renames another", async () => {
    asGuest("edit");
    render(<GuestDeliver />);
    await userEvent.click(
      await screen.findByRole("button", { name: /^Chapters/ }),
    );
    const title = await screen.findByRole("textbox", {
      name: "Title of Intro",
    });
    await userEvent.type(title, " two");
    act(() => {
      const { project, setProject } = useDawStore.getState();
      if (!project) throw new Error("no project");
      setProject({
        ...project,
        chapters: [
          { time: 10, title: "Intro" },
          { time: 60, title: "Rivers" },
        ],
      });
    });
    expect(title).toHaveFocus();
    expect(title).toHaveValue("Intro two");
    await userEvent.keyboard("{Escape}");
    act(() => title.blur());
    await screen.findByRole("textbox", { name: "Title of Rivers" });
  });

  it("shows only the 4 Editor Readiness checks (no Loudness, Peaks, Chapters, or Edits saved rows)", async () => {
    asGuest("edit");
    render(
      <EditorCutTotal.Provider value={24}>
        <GuestDeliver />
      </EditorCutTotal.Provider>,
    );
    await screen.findByRole("heading", { name: "Episode file" });
    await userEvent.click(
      screen.getByRole("button", { name: "Ready to export" }),
    );
    expect(screen.getByText("Suggestions decided")).toBeInTheDocument();
    expect(screen.getByText("Comments resolved")).toBeInTheDocument();
    expect(screen.getByText("Unsure words checked")).toBeInTheDocument();
    expect(screen.getByText("Mix up to date")).toBeInTheDocument();
    expect(screen.queryByText("Edits saved")).toBeNull();
    expect(screen.queryByText("Loudness")).toBeNull();
  });

  it("offers no Download all when the host lists no current file to pack", async () => {
    listed.list.mockResolvedValue({
      inventory: { files: FILES, archive: null },
      revision: "first",
    });
    asGuest("edit");
    render(<GuestDeliver />);
    await screen.findByRole("link", { name: /^Download ep\.mp3/ });
    expect(screen.queryByRole("link", { name: /^Download all/ })).toBeNull();
  });

  it("says so when the host has exported nothing yet", async () => {
    listed.list.mockResolvedValue({
      inventory: { files: [], archive: null },
      revision: "first",
      guestRender: true,
    });
    asGuest("edit");
    render(<GuestDeliver />);
    expect(
      await screen.findByText(
        "No exported files yet. Use Export to make them.",
      ),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Export" })).toBeEnabled();
  });

  it("omits Export and never marks Episode file Next when exports from share links are off", async () => {
    listed.list.mockResolvedValue({
      inventory: { files: [], archive: null },
      revision: "first",
      exporting: false,
      guestRender: false,
    });
    asGuest("edit");
    render(<GuestDeliver />);
    expect(
      await screen.findByText("No exported files yet. Ask the host to export."),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Export" })).toBeNull();
    expect(screen.queryByText("Next")).toBeNull();
    await waitFor(() => {
      expect(useDawStore.getState().guestExportGate).toEqual({
        canStart: false,
        reason: "The host has not turned on exports from share links.",
      });
    });
  });

  it("shows the Editor a pending listing and a retry after a failure", async () => {
    let rejectListing!: (reason: Error) => void;
    listed.list.mockImplementationOnce(
      () =>
        new Promise((_, reject) => {
          rejectListing = reject;
        }),
    );
    asGuest("edit");
    render(<GuestDeliver />);

    expect(screen.getByText("Loading exported files…")).toBeInTheDocument();
    expect(screen.queryByText(/^No exported files yet/)).toBeNull();
    rejectListing(new Error("Internal listing error"));
    expect(
      await screen.findByText("Exported files could not be loaded."),
    ).toBeInTheDocument();
    expect(screen.queryByText("Internal listing error")).toBeNull();

    await userEvent.click(
      screen.getByRole("button", { name: "Retry loading exported files" }),
    );
    expect(
      await screen.findByRole("link", { name: /^Download ep\.mp3/ }),
    ).toBeInTheDocument();
    expect(
      screen.queryByText("Exported files could not be loaded."),
    ).toBeNull();
    expect(listed.list).toHaveBeenCalledTimes(2);
  });

  it("disables Download all and rows while an export runs", async () => {
    listed.list.mockResolvedValue({
      inventory: { files: FILES, archive: ARCHIVE },
      revision: "first",
      exporting: true,
    });
    asGuest("edit");
    render(<GuestDeliver />);

    const mp3 = await screen.findByRole("button", {
      name: /^Download ep\.mp3/,
    });
    expect(mp3).toBeGated();
    expect(
      screen.getByRole("button", { name: /^Download all 3 files/ }),
    ).toBeGated();
    expect(screen.queryByRole("link", { name: /^Download/ })).toBeNull();
    expect(
      screen.getAllByText("Exporting now. Download when it finishes.").length,
    ).toBeGreaterThan(0);
  });

  it.each(["comment", "view"] as const)(
    "shows a %s link no files and asks the server for none",
    (mode) => {
      asGuest(mode);
      render(<GuestDeliver />);
      expect(
        screen.queryByRole("heading", { name: "Episode file" }),
      ).toBeNull();
      expect(screen.queryByRole("link", { name: /^Download/ })).toBeNull();
      expect(listed.list).not.toHaveBeenCalled();
    },
  );
});

describe("GuestDeliver export", () => {
  const exportButton = () => screen.getByRole("button", { name: "Export" });

  it("gives an Editor an Export button when exports are on and keeps Download all primary", async () => {
    asGuest("edit");
    render(<GuestDeliver />);
    await screen.findByRole("link", { name: /^Download ep\.mp3/ });
    expect(exportButton()).toBeEnabled();
    expect(
      screen.getByText(
        "Export replaces files with the same name, including the feed.",
      ),
    ).toBeInTheDocument();
  });

  it.each(["comment", "view"] as const)("shows a %s link no Export", (mode) => {
    asGuest(mode);
    render(<GuestDeliver />);
    expect(screen.queryByRole("button", { name: "Export" })).toBeNull();
    expect(screen.queryByText(/replaces files with the same name/)).toBeNull();
  });

  it("starts one export, shows Starting export. until the files read settles, then Exporting now.", async () => {
    let finishRead!: (value: unknown) => void;
    const empty = { files: [], archive: null };
    listed.list.mockResolvedValue({
      inventory: empty,
      revision: "first",
      guestRender: true,
    });
    asGuest("edit");
    render(<GuestDeliver />);
    const useExport = "No exported files yet. Use Export to make them.";
    await screen.findByText(useExport);

    listed.list.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finishRead = resolve;
        }),
    );
    await userEvent.dblClick(exportButton());
    expect(listed.start).toHaveBeenCalledTimes(1);
    expect(listed.start).toHaveBeenCalledWith(shareProjectKey("tok123"));
    expect(screen.queryByRole("button", { name: "Export" })).toBeNull();
    expect(screen.getByText("Starting export.")).toBeInTheDocument();
    expect(screen.queryByText(useExport)).toBeNull();

    await act(async () => {
      finishRead({
        inventory: empty,
        revision: "second",
        exporting: true,
        guestRender: true,
      });
    });
    expect(
      (await screen.findAllByText("Exporting now. Download when it finishes."))
        .length,
    ).toBeGreaterThan(0);
    expect(screen.queryByText("Starting export.")).toBeNull();
    expect(screen.queryByText(useExport)).toBeNull();
  });

  it.each([
    [409, "job_running", "Another job is running. Try again shortly."],
    [
      403,
      "share_capability_required",
      "Exports from this link are not allowed.",
    ],
    [429, null, "Too many requests. Try again soon."],
  ])(
    "shows fixed copy for a %s refusal and keeps Export usable",
    async (status, code, copy) => {
      listed.start.mockRejectedValueOnce(
        new ApiError("host words that must not show", code, status),
      );
      asGuest("edit");
      render(<GuestDeliver />);
      await screen.findByRole("link", { name: /^Download ep\.mp3/ });
      await userEvent.click(exportButton());
      expect(await screen.findByText(copy)).toBeInTheDocument();
      expect(screen.queryByText("host words that must not show")).toBeNull();
      expect(exportButton()).toBeEnabled();
    },
  );

  it("says a failed export did not finish, with fixed copy", async () => {
    listed.failed.mockResolvedValue(true);
    asGuest("edit");
    render(<GuestDeliver />);
    await screen.findByRole("link", { name: /^Download ep\.mp3/ });
    await userEvent.click(exportButton());
    expect(
      await screen.findByText(
        "The export did not finish. Try again, or ask the host.",
      ),
    ).toBeInTheDocument();
    expect(listed.failed).toHaveBeenCalledTimes(1);
  });

  it("holds Export button and waits on exportRequested until guestRender is known true, and resets gate on unmount", async () => {
    let resolveList!: (value: unknown) => void;
    listed.list.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveList = resolve;
        }),
    );
    asGuest("edit");
    useDawStore.setState((s) => ({
      chrome: { ...s.chrome, exportRequested: true },
    }));
    const view = render(<GuestDeliver />);
    expect(screen.queryByRole("button", { name: "Export" })).toBeNull();
    expect(listed.start).not.toHaveBeenCalled();

    await act(async () => {
      resolveList({
        inventory: { files: FILES, archive: ARCHIVE },
        revision: "first",
        exporting: false,
        guestRender: false,
      });
    });
    expect(listed.start).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "Export" })).toBeNull();
    await waitFor(() => {
      expect(useDawStore.getState().chrome.exportRequested).toBe(false);
    });
    await waitFor(() => {
      expect(useDawStore.getState().guestExportGate).toEqual({
        canStart: false,
        reason: "The host has not turned on exports from share links.",
      });
    });

    view.unmount();
    await waitFor(() => {
      expect(useDawStore.getState().guestExportGate).toBeNull();
    });
  });

  it("uses Then: when guestRender is false and calls setDeliverSkip when Editor skips empty Chapters", async () => {
    listed.list.mockResolvedValueOnce({
      inventory: { files: FILES, archive: ARCHIVE },
      revision: "first",
      exporting: false,
      guestRender: false,
    });
    asGuest("edit", []);
    render(<GuestDeliver />);
    expect(await screen.findByText(/Then:/)).toBeInTheDocument();
    expect(screen.queryByText(/After export:/)).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: /^Chapters/ }));
    await userEvent.click(
      await screen.findByRole("button", { name: "Skip for this episode" }),
    );
    expect(listed.setDeliverSkip).toHaveBeenCalledWith(
      "share:tok123",
      "chapters",
      true,
    );
  });

  it("follows the host's chapters when this device can't keep edits", async () => {
    waiting.broken = true;
    asGuest("edit");
    render(<GuestDeliver />);
    await userEvent.click(
      await screen.findByRole("button", { name: /^Chapters/ }),
    );
    const { project } = useDawStore.getState();
    act(() =>
      useDawStore.getState().setProject({
        ...project!,
        chapters: [{ time: 10, title: "Hello" }],
      }),
    );
    expect(await screen.findByDisplayValue("Hello")).toBeInTheDocument();
  });

  const addAtPlayhead = async () => {
    asGuest("edit");
    useDawStore.setState({ playheadSec: 60 });
    render(<GuestDeliver />);
    await userEvent.click(
      await screen.findByRole("button", { name: /^Chapters/ }),
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Add at playhead" }),
    );
    await userEvent.click(document.body);
  };
  const titles = () => screen.queryAllByRole("textbox", { name: /^Title of/ });

  it("keeps a chapter that could not be saved, and says so", async () => {
    listed.addChapter.mockRejectedValue(
      new ApiError("The host is out of space.", "disk_full", 507),
    );
    await addAtPlayhead();
    expect(
      await screen.findByText("Could not save your changes"),
    ).toBeInTheDocument();
    expect(titles()).toHaveLength(2);
    await userEvent.click(
      screen.getByRole("button", { name: "Show the saved version" }),
    );
    expect(screen.queryByText("Could not save your changes")).toBeNull();
    expect(titles()).toHaveLength(1);
  });

  it("keeps a chapter that waits for the connection, and says so", async () => {
    waiting.count = 1;
    await addAtPlayhead();
    expect(await screen.findByText("Not saved yet")).toBeInTheDocument();
    expect(titles()).toHaveLength(2);
  });
});
