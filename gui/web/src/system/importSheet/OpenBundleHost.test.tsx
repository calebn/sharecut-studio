import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as inboxApi from "../../api/inbox";
import * as kitsApi from "../../api/kits";
import * as segmentsApi from "../../api/segments";
import {
  _resetOpenBundleQueueForTests,
  OPEN_BUNDLE_EVENT,
  OPEN_BUNDLE_QUEUE_KEY,
} from "../../desktop/openBundleQueue";
import {
  _resetPageCloseRiskForTests,
  CLOSE_GUARD_PARAM,
} from "../../desktop/useDesktopCloseGuard";
import { KIT_FILE, KIT_TOKEN, waitingKit } from "../../kits/fixtures";
import { KitLibrary } from "../../kits/KitLibrary";
import { useKitLibrary } from "../../kits/useKitLibrary";
import { SEGMENT_FILE, waiting } from "../../segments/fixtures";
import {
  LIBRARY_CHANGED_EVENT,
  segmentIdOf,
} from "../../segments/libraryChanged";
import { SegmentLibrary } from "../../segments/SegmentLibrary";
import { useSegmentLibrary } from "../../segments/useSegmentLibrary";
import { useDawStore } from "../../state/dawStore";
import { at, first } from "../../test/at";
import { stubViewportShell } from "../../test/viewportShell";
import { ApiError } from "../../utils/apiError";
import { BundleImportHost } from "./BundleImportHost";
import {
  OPEN_FILE_FAILED,
  OPEN_FILE_GONE,
  OPEN_FILE_TOO_LARGE,
} from "./bundleCopy";
import {
  FETCH_TIMEOUT_MS,
  FINISH_THE_TAKE,
  MAX_RECEIVED_BYTES,
  OpenBundleHost,
} from "./OpenBundleHost";
import { _resetOpenImportForTests, holdOpenImport } from "./openImportSignal";

const { isTauri } = vi.hoisted(() => ({ isTauri: vi.fn(() => true) }));
vi.mock("@tauri-apps/api/core", () => ({ isTauri }));
vi.mock("../../api/inbox", () => ({
  fetchInboxFile: vi.fn(),
  dropInboxFile: vi.fn(),
}));
vi.mock("../../api/segments", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/segments")>()),
  loadSegments: vi.fn(),
  previewSegmentImport: vi.fn(),
  commitSegmentImport: vi.fn(),
  cancelSegmentImport: vi.fn(),
}));
vi.mock("../../api/kits", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/kits")>()),
  loadKits: vi.fn(),
  previewKitImport: vi.fn(),
  cancelKitImport: vi.fn(),
  commitKitImport: vi.fn(),
}));

const fetchInbox = vi.mocked(inboxApi.fetchInboxFile);
const dropInbox = vi.mocked(inboxApi.dropInboxFile);
const loadSegments = vi.mocked(segmentsApi.loadSegments);
const loadKits = vi.mocked(kitsApi.loadKits);
const previewKit = vi.mocked(kitsApi.previewKitImport);
const commitKit = vi.mocked(kitsApi.commitKitImport);
const previewSegment = vi.mocked(segmentsApi.previewSegmentImport);
const commitSegment = vi.mocked(segmentsApi.commitSegmentImport);
const cancelSegment = vi.mocked(segmentsApi.cancelSegmentImport);

const ID = "0f8fad5b-d9cb-469f-a165-70867728950e";
const ID_2 = "1f8fad5b-d9cb-469f-a165-70867728950e";
const NAME = "cold-open.sharecutseg";
const said = () => useDawStore.getState().statusAnnouncement;

function push(id = ID, name = NAME, size = 1000) {
  const holder = window as unknown as Record<string, unknown[] | undefined>;
  const queue = holder[OPEN_BUNDLE_QUEUE_KEY] ?? [];
  queue.push({ id, name, size });
  holder[OPEN_BUNDLE_QUEUE_KEY] = queue;
  act(() => {
    window.dispatchEvent(new CustomEvent(OPEN_BUNDLE_EVENT));
  });
}

/** What Home and the Library sheet each are: a host with its own lists, listening for drops. */
function ListHost({ label }: { label: string }) {
  const segments = useSegmentLibrary(true);
  const kits = useKitLibrary(true);
  return (
    <BundleImportHost segments={segments} kits={kits}>
      <section aria-label={label}>
        <SegmentLibrary library={segments} layout="list" />
        <KitLibrary library={kits} />
      </section>
    </BundleImportHost>
  );
}

beforeEach(() => {
  stubViewportShell("desktop");
  isTauri.mockReturnValue(true);
  useDawStore.setState({ guestMode: null, statusAnnouncement: "" });
  fetchInbox.mockReset().mockResolvedValue(SEGMENT_FILE());
  dropInbox.mockReset().mockResolvedValue(undefined);
  loadSegments.mockReset().mockResolvedValue([]);
  loadKits.mockReset().mockResolvedValue([]);
  previewSegment.mockReset().mockResolvedValue(waiting());
  commitSegment
    .mockReset()
    .mockResolvedValue({ status: "added", id: "cold-open-1", version: 1 });
  cancelSegment.mockReset().mockResolvedValue(undefined);
  previewKit.mockReset().mockResolvedValue(waitingKit());
  commitKit.mockReset().mockResolvedValue({
    kit: { status: "added", id: "show-kit-1a2b3c4d", version: 1 },
    segments: [],
  });
  vi.mocked(kitsApi.cancelKitImport).mockResolvedValue(undefined);
  _resetOpenBundleQueueForTests();
  _resetOpenImportForTests();
  window.history.replaceState(null, "", "/");
});

afterEach(() => {
  _resetPageCloseRiskForTests();
  window.history.replaceState(null, "", "/");
  vi.restoreAllMocks();
});

const sheet = (timeout = 1000) =>
  screen.findByRole("dialog", { name: "Import a segment" }, { timeout });

describe("OpenBundleHost", () => {
  it("stages a file queued before it mounted, reading it by id and dropping the inbox copy", async () => {
    push();
    render(<OpenBundleHost />);
    await sheet();
    expect(fetchInbox).toHaveBeenCalledExactlyOnceWith(
      ID,
      NAME,
      expect.any(AbortSignal),
    );
    expect(dropInbox).toHaveBeenCalledExactlyOnceWith(ID);
    expect(first(previewSegment.mock.calls)[0].name).toBe(
      "cold-open.sharecutseg",
    );
  });

  it("stages a file pushed while it is mounted, and each id once", async () => {
    render(<OpenBundleHost />);
    expect(fetchInbox).not.toHaveBeenCalled();
    push();
    push();
    await sheet();
    expect(fetchInbox).toHaveBeenCalledTimes(1);
  });

  it("renders nothing and reads nothing outside the app", async () => {
    isTauri.mockReturnValue(false);
    push();
    const view = render(<OpenBundleHost />);
    expect(view.container).toBeEmptyDOMElement();
    expect(document.querySelector("input[type=file]")).toBeNull();
    await act(async () => {
      await Promise.resolve();
    });
    expect(fetchInbox).not.toHaveBeenCalled();
    expect(
      (window as unknown as Record<string, unknown[]>)[OPEN_BUNDLE_QUEUE_KEY],
    ).toHaveLength(1);
  });

  it("renders nothing for a guest", async () => {
    useDawStore.setState({ guestMode: "review" } as never);
    push();
    const view = render(<OpenBundleHost />);
    expect(view.container).toBeEmptyDOMElement();
    expect(document.querySelector("input[type=file]")).toBeNull();
    await act(async () => {
      await Promise.resolve();
    });
    expect(fetchInbox).not.toHaveBeenCalled();
    expect(
      (window as unknown as Record<string, unknown[]>)[OPEN_BUNDLE_QUEUE_KEY],
    ).toHaveLength(1);
  });

  it("says the file can't be found on a 404 and leaves nothing to delete", async () => {
    fetchInbox.mockRejectedValue(
      new ApiError("gone", "import_inbox_unknown", 404),
    );
    push();
    render(<OpenBundleHost />);
    await waitFor(() => expect(said()).toBe(OPEN_FILE_GONE));
    expect(OPEN_FILE_GONE).toContain("can't be found");
    expect(dropInbox).not.toHaveBeenCalled();
    expect(previewSegment).not.toHaveBeenCalled();
  });

  it("says it couldn't open the file on a network failure and keeps the copy", async () => {
    fetchInbox.mockRejectedValue(new ApiError("offline", "network_error"));
    push();
    render(<OpenBundleHost />);
    await waitFor(() => expect(said()).toBe(OPEN_FILE_FAILED));
    expect(dropInbox).not.toHaveBeenCalled();
    expect(previewSegment).not.toHaveBeenCalled();
  });

  it("says it couldn't open the file on a transient 503 and keeps the copy", async () => {
    fetchInbox.mockRejectedValue(
      new ApiError("busy", "service_unavailable", 503),
    );
    push();
    render(<OpenBundleHost />);
    await waitFor(() => expect(said()).toBe(OPEN_FILE_FAILED));
    expect(dropInbox).not.toHaveBeenCalled();
    expect(previewSegment).not.toHaveBeenCalled();
  });

  it("says it couldn't open the file on a permanent 400 and drops the copy", async () => {
    fetchInbox.mockRejectedValue(new ApiError("bad", "bad_request", 400));
    push();
    render(<OpenBundleHost />);
    await waitFor(() => expect(said()).toBe(OPEN_FILE_FAILED));
    expect(dropInbox).toHaveBeenCalledExactlyOnceWith(ID);
    expect(previewSegment).not.toHaveBeenCalled();
  });

  it("refuses a file over the in-memory ceiling before reading it", async () => {
    push(ID, NAME, MAX_RECEIVED_BYTES + 1);
    render(<OpenBundleHost />);
    await waitFor(() => expect(said()).toBe(OPEN_FILE_TOO_LARGE));
    expect(fetchInbox).not.toHaveBeenCalled();
    expect(dropInbox).toHaveBeenCalledExactlyOnceWith(ID);
  });

  it("opens a file of exactly the ceiling: only one byte over is refused", async () => {
    push(ID, NAME, MAX_RECEIVED_BYTES);
    render(<OpenBundleHost />);
    await sheet();
    expect(fetchInbox).toHaveBeenCalledExactlyOnceWith(
      ID,
      NAME,
      expect.any(AbortSignal),
    );
    expect(said()).not.toBe(OPEN_FILE_TOO_LARGE);
    expect(dropInbox).toHaveBeenCalledExactlyOnceWith(ID);
  });

  it("refuses a file that is not a segment or kit and still moves to the next", async () => {
    fetchInbox.mockResolvedValueOnce(new File(["x"], "notes.zip"));
    push(ID, "notes.zip");
    push(ID_2);
    fetchInbox.mockResolvedValueOnce(SEGMENT_FILE());
    render(<OpenBundleHost />);
    await sheet();
    expect(fetchInbox).toHaveBeenCalledTimes(2);
  });

  it("stages two files one after another, the second once the first sheet closes", async () => {
    push(ID);
    push(ID_2, "second.sharecutseg");
    render(<OpenBundleHost />);
    const first = await sheet();
    expect(fetchInbox).toHaveBeenCalledTimes(1);
    await userEvent.click(
      within(first).getByRole("button", { name: "Cancel" }),
    );
    await waitFor(() => expect(fetchInbox).toHaveBeenCalledTimes(2));
    await sheet();
    expect(at(fetchInbox.mock.calls, 1).slice(0, 2)).toEqual([
      ID_2,
      "second.sharecutseg",
    ]);
  });

  it("adds to the library through the shared sheet", async () => {
    push();
    render(<OpenBundleHost />);
    const dialog = await sheet();
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Add to library" }),
    );
    await waitFor(() => expect(commitSegment).toHaveBeenCalled());
    await waitFor(() =>
      expect(
        screen.queryByRole("dialog", { name: "Import a segment" }),
      ).toBeNull(),
    );
  });

  it("holds the file while another host has a sheet open, then opens it", async () => {
    const home = render(<ListHost label="Home" />);
    const mine = new File(["zip"], "mine.sharecutseg", {
      type: "application/zip",
    });
    await userEvent.upload(
      home.container.querySelector("input[type=file]") as HTMLInputElement,
      mine,
    );
    const open = await sheet();
    render(<OpenBundleHost />);
    push();
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 50));
    });
    expect(fetchInbox).not.toHaveBeenCalled();
    await userEvent.click(within(open).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(fetchInbox).toHaveBeenCalledTimes(1));
    await sheet();
  });

  it("holds the file while a take is armed, says so once, and opens it when the take ends", async () => {
    window.history.replaceState(null, "", `/?${CLOSE_GUARD_PARAM}=host`);
    push();
    render(<OpenBundleHost />);
    await waitFor(() => expect(said()).toBe(FINISH_THE_TAKE));
    expect(fetchInbox).not.toHaveBeenCalled();
    expect(window.location.search).toBe(`?${CLOSE_GUARD_PARAM}=host`);
    window.history.replaceState(null, "", "/");
    await waitFor(() => expect(fetchInbox).toHaveBeenCalledTimes(1), {
      timeout: 3000,
    });
    await sheet();
    expect(window.location.pathname).toBe("/");
  });

  it("keeps a file whose fetch finishes under a busy signal, opening it once only when released", async () => {
    let finish: (file: File) => void = () => {};
    fetchInbox.mockReset().mockReturnValue(
      new Promise<File>((resolve) => {
        finish = resolve;
      }),
    );
    push();
    render(<OpenBundleHost />);
    await waitFor(() => expect(fetchInbox).toHaveBeenCalledTimes(1));
    let release = () => {};
    act(() => {
      release = holdOpenImport();
    });
    await act(async () => {
      finish(SEGMENT_FILE());
      await new Promise((resolve) => setTimeout(resolve, 50));
    });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(previewSegment).not.toHaveBeenCalled();
    act(() => release());
    await sheet();
    expect(screen.getAllByRole("dialog")).toHaveLength(1);
    expect(fetchInbox).toHaveBeenCalledTimes(1);
    expect(previewSegment).toHaveBeenCalledTimes(1);
  });

  it("keeps a file whose fetch finishes while a take is armed, opening and dropping it only when the take ends", async () => {
    let finish: (file: File) => void = () => {};
    fetchInbox.mockReset().mockReturnValue(
      new Promise<File>((resolve) => {
        finish = resolve;
      }),
    );
    push();
    render(<OpenBundleHost />);
    await waitFor(() => expect(fetchInbox).toHaveBeenCalledTimes(1));
    window.history.replaceState(null, "", `/?${CLOSE_GUARD_PARAM}=host`);
    await act(async () => {
      finish(SEGMENT_FILE());
      await Promise.resolve();
    });
    await waitFor(() => expect(said()).toBe(FINISH_THE_TAKE));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(previewSegment).not.toHaveBeenCalled();
    expect(dropInbox).not.toHaveBeenCalled();
    window.history.replaceState(null, "", "/");
    await sheet(3000);
    expect(fetchInbox).toHaveBeenCalledTimes(1);
    expect(dropInbox).toHaveBeenCalledExactlyOnceWith(ID);
    expect(previewSegment).toHaveBeenCalledTimes(1);
  });

  it("never drops the inbox copy if unmounted while a hold is active", async () => {
    let finish: (file: File) => void = () => {};
    fetchInbox.mockReset().mockReturnValue(
      new Promise<File>((resolve) => {
        finish = resolve;
      }),
    );
    push();
    const view = render(<OpenBundleHost />);
    await waitFor(() => expect(fetchInbox).toHaveBeenCalledTimes(1));
    window.history.replaceState(null, "", `/?${CLOSE_GUARD_PARAM}=host`);
    await act(async () => {
      finish(SEGMENT_FILE());
      await Promise.resolve();
    });
    await waitFor(() => expect(said()).toBe(FINISH_THE_TAKE));
    expect(dropInbox).not.toHaveBeenCalled();
    view.unmount();
    await act(async () => {
      await Promise.resolve();
    });
    expect(dropInbox).not.toHaveBeenCalled();
  });

  it("moves on to the next file when handing one over throws", async () => {
    const activeDesc = Object.getOwnPropertyDescriptor(
      Document.prototype,
      "activeElement",
    );
    vi.spyOn(document, "activeElement", "get").mockImplementation(function (
      this: Document,
    ) {
      if (fetchInbox.mock.calls.length === 1) throw new Error("boom");
      return activeDesc?.get?.call(this) ?? null;
    });
    push(ID);
    push(ID_2, "second.sharecutseg");
    render(<OpenBundleHost />);
    await sheet();
    expect(fetchInbox).toHaveBeenCalledTimes(2);
    expect(said()).toBe(OPEN_FILE_FAILED);
    expect(previewSegment).toHaveBeenCalledTimes(1);
  });

  it("offers a held file again after the host unmounts and mounts again", async () => {
    window.history.replaceState(null, "", `/?${CLOSE_GUARD_PARAM}=host`);
    push();
    render(<OpenBundleHost />);
    await waitFor(() => expect(said()).toBe(FINISH_THE_TAKE));
    act(() => useDawStore.setState({ guestMode: "review" } as never));
    act(() => useDawStore.setState({ guestMode: null }));
    window.history.replaceState(null, "", "/");
    await sheet(2000);
    expect(dropInbox).toHaveBeenCalledExactlyOnceWith(ID);
    expect(previewSegment).toHaveBeenCalledTimes(1);
  });

  it("offers a file whose read was cut short by an unmount when the host mounts again", async () => {
    fetchInbox.mockReset().mockImplementationOnce(
      (_id, _name, signal) =>
        new Promise<File>((_, reject) => {
          signal?.addEventListener("abort", () =>
            reject(new DOMException("aborted", "AbortError")),
          );
        }),
    );
    fetchInbox.mockResolvedValue(SEGMENT_FILE());
    push();
    const view = render(<OpenBundleHost />);
    await waitFor(() => expect(fetchInbox).toHaveBeenCalledTimes(1));
    view.unmount();
    render(<OpenBundleHost />);
    await sheet();
    expect(fetchInbox).toHaveBeenCalledTimes(2);
    expect(dropInbox).toHaveBeenCalledExactlyOnceWith(ID);
  });

  it("does not offer a finished file again when the host mounts again", async () => {
    push();
    const view = render(<OpenBundleHost />);
    const dialog = await sheet();
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Cancel" }),
    );
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    view.unmount();
    render(<OpenBundleHost />);
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 50));
    });
    expect(fetchInbox).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("does not offer a file again after a remount once its sheet has opened", async () => {
    push();
    render(<OpenBundleHost />);
    await sheet();
    act(() => useDawStore.setState({ guestMode: "review" } as never));
    act(() => useDawStore.setState({ guestMode: null }));
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 50));
    });
    expect(fetchInbox).toHaveBeenCalledTimes(1);
    expect(previewSegment).toHaveBeenCalledTimes(1);
  });

  it("does not offer a refused file again after a remount", async () => {
    push(ID, NAME, MAX_RECEIVED_BYTES + 1);
    const view = render(<OpenBundleHost />);
    await waitFor(() => expect(said()).toBe(OPEN_FILE_TOO_LARGE));
    view.unmount();
    render(<OpenBundleHost />);
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 50));
    });
    expect(fetchInbox).not.toHaveBeenCalled();
    expect(dropInbox).toHaveBeenCalledExactlyOnceWith(ID);
  });

  it("aborts the fetch on unmount and does not open or drop anything", async () => {
    let seen: AbortSignal | undefined;
    fetchInbox.mockReset().mockImplementation((_id, _name, signal) => {
      seen = signal;
      return new Promise<File>((_, reject) => {
        signal?.addEventListener("abort", () =>
          reject(new DOMException("aborted", "AbortError")),
        );
      });
    });
    push();
    const view = render(<OpenBundleHost />);
    await waitFor(() => expect(fetchInbox).toHaveBeenCalledTimes(1));
    expect(seen?.aborted).toBe(false);
    view.unmount();
    expect(seen?.aborted).toBe(true);
    await act(async () => {
      await Promise.resolve();
    });
    expect(said()).toBe("");
    expect(dropInbox).not.toHaveBeenCalled();
    expect(previewSegment).not.toHaveBeenCalled();
  });

  it("with Home, the Library sheet and this host mounted, opens one sheet and refreshes both lists", async () => {
    render(
      <>
        <ListHost label="Home" />
        <ListHost label="Library" />
        <OpenBundleHost />
      </>,
    );
    await waitFor(() => expect(loadSegments).toHaveBeenCalledTimes(2));
    const kitReads = loadKits.mock.calls.length;
    push();
    const dialog = await sheet();
    expect(screen.getAllByRole("dialog")).toHaveLength(1);
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Add to library" }),
    );
    await waitFor(() => expect(loadSegments).toHaveBeenCalledTimes(4));
    expect(loadKits.mock.calls.length).toBeGreaterThan(kitReads);
  });

  it("with a kit opened and added, reads the Kits and Segments lists again", async () => {
    fetchInbox.mockResolvedValue(KIT_FILE());
    loadKits
      .mockReset()
      .mockResolvedValueOnce([])
      .mockResolvedValue([
        {
          id: "show-kit-1a2b3c4d",
          name: "Show Kit",
          version: 1,
          versions: [1],
          entries: [],
        } as never,
      ]);
    render(
      <>
        <ListHost label="Home" />
        <OpenBundleHost />
      </>,
    );
    await waitFor(() => expect(loadKits).toHaveBeenCalledTimes(1));
    const segmentReads = loadSegments.mock.calls.length;
    push(ID, "show-kit.sharecutkit");
    const dialog = await screen.findByRole(
      "dialog",
      { name: "Import a kit" },
      { timeout: 1000 },
    );
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Add to library" }),
    );
    await waitFor(() => expect(commitKit).toHaveBeenCalledWith(KIT_TOKEN));
    await waitFor(() => expect(loadKits.mock.calls.length).toBeGreaterThan(1));
    expect(loadSegments.mock.calls.length).toBeGreaterThan(segmentReads);
  });

  it.each([
    [
      "a new segment in it",
      [{ status: "added", id: "intro-new", version: 1 }],
      [undefined, "intro-new"],
    ],
    ["nothing new in it", [], [undefined, undefined]],
  ])(
    "announces a kit added with %s once for the Kits list and once for the Segments list",
    async (_label, segments, expected) => {
      fetchInbox.mockResolvedValue(KIT_FILE());
      commitKit.mockResolvedValue({
        kit: { status: "added", id: "show-kit-1a2b3c4d", version: 1 },
        segments,
      } as never);
      const heard: (string | undefined)[] = [];
      const listen = (event: Event) => heard.push(segmentIdOf(event));
      window.addEventListener(LIBRARY_CHANGED_EVENT, listen);
      try {
        render(<OpenBundleHost />);
        push(ID, "show-kit.sharecutkit");
        const dialog = await screen.findByRole(
          "dialog",
          { name: "Import a kit" },
          { timeout: 1000 },
        );
        await userEvent.click(
          within(dialog).getByRole("button", { name: "Add to library" }),
        );
        await waitFor(() => expect(commitKit).toHaveBeenCalled());
        await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      } finally {
        window.removeEventListener(LIBRARY_CHANGED_EVENT, listen);
      }
      expect(heard).toEqual(expected);
    },
  );

  it("returns focus to the main region when nothing had focus to go back to", async () => {
    const main = document.createElement("main");
    document.body.append(main);
    push();
    render(<OpenBundleHost />);
    const dialog = await sheet();
    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(dialog).not.toBeInTheDocument());
    await waitFor(() => expect(main).toHaveFocus());
    main.remove();
  });
});

function dropOnDocument(file: File) {
  const event = new Event("drop", { bubbles: true, cancelable: true });
  Object.assign(event, {
    dataTransfer: { files: [file], types: ["Files"], dropEffect: "none" },
  });
  act(() => {
    document.body.dispatchEvent(event);
  });
  return event;
}

describe("OpenBundleHost gates and timing", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  const armTake = () =>
    window.history.replaceState(null, "", `/?${CLOSE_GUARD_PARAM}=host`);
  const disarmTake = () => window.history.replaceState(null, "", "/");
  const advance = (ms: number) =>
    act(async () => {
      await vi.advanceTimersByTimeAsync(ms);
    });

  it("does not take a file dropped on the page: only Home and the Library sheet listen", async () => {
    render(<OpenBundleHost />);
    const event = dropOnDocument(SEGMENT_FILE());
    await act(async () => {
      await Promise.resolve();
    });
    expect(event.defaultPrevented).toBe(false);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(previewSegment).not.toHaveBeenCalled();
  });

  it("announces Finish the take once while the same take stays armed", async () => {
    vi.useFakeTimers();
    armTake();
    push();
    const announce = vi.spyOn(useDawStore.getState(), "announceStatus");
    render(<OpenBundleHost />);
    await advance(0);
    await advance(3500);
    const told = announce.mock.calls.filter(([m]) => m === FINISH_THE_TAKE);
    expect(told).toHaveLength(1);
    expect(fetchInbox).not.toHaveBeenCalled();
  });

  it("retries a held file no sooner than once a second", async () => {
    vi.useFakeTimers();
    armTake();
    push();
    render(<OpenBundleHost />);
    await advance(0);
    disarmTake();
    await advance(900);
    expect(fetchInbox).not.toHaveBeenCalled();
    await advance(150);
    expect(fetchInbox).toHaveBeenCalledTimes(1);
  });

  it("does not drop or open a file whose fetch resolves after the host unmounted", async () => {
    let finish: (file: File) => void = () => {};
    fetchInbox.mockReset().mockReturnValue(
      new Promise<File>((resolve) => {
        finish = resolve;
      }),
    );
    push();
    const view = render(<OpenBundleHost />);
    await waitFor(() => expect(fetchInbox).toHaveBeenCalledTimes(1));
    view.unmount();
    await act(async () => {
      finish(SEGMENT_FILE());
      await Promise.resolve();
    });
    expect(dropInbox).not.toHaveBeenCalled();
    expect(previewSegment).not.toHaveBeenCalled();
    expect(said()).toBe("");
  });

  it("does not open a handed-over id again when it is announced once more", async () => {
    push();
    render(<OpenBundleHost />);
    const dialog = await sheet();
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Cancel" }),
    );
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    push();
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 50));
    });
    expect(fetchInbox).toHaveBeenCalledTimes(1);
    expect(previewSegment).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("gives up on a hung read after the timeout, says it couldn't open it, keeps the copy, and moves on", async () => {
    vi.useFakeTimers();
    fetchInbox.mockReset().mockImplementation((id, _name, signal) =>
      id === ID
        ? new Promise<File>((_, reject) => {
            signal?.addEventListener("abort", () =>
              reject(new DOMException("aborted", "AbortError")),
            );
          })
        : Promise.resolve(SEGMENT_FILE()),
    );
    push(ID);
    push(ID_2, "second.sharecutseg");
    render(<OpenBundleHost />);
    await advance(FETCH_TIMEOUT_MS - 1000);
    expect(fetchInbox).toHaveBeenCalledTimes(1);
    expect(said()).toBe("");
    await advance(1000);
    expect(said()).toBe(OPEN_FILE_FAILED);
    expect(dropInbox).not.toHaveBeenCalledWith(ID);
    await advance(0);
    expect(fetchInbox).toHaveBeenCalledTimes(2);
    expect(previewSegment).toHaveBeenCalledTimes(1);
    expect(dropInbox).toHaveBeenCalledExactlyOnceWith(ID_2);
  });
});
