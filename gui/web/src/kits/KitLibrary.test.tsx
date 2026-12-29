import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ComponentType } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import preview from "../../.storybook/preview";
import * as api from "../api/kits";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { first } from "../test/at";
import { deferred } from "../test/deferred";
import { ApiError } from "../utils/apiError";
import {
  DAMAGED,
  HEALTHY,
  KITS,
  MULTI_VERSION,
  UNREADABLE,
  UNUSABLE,
} from "./fixtures";
import { KitLibrary } from "./KitLibrary";
import * as stories from "./KitLibrary.stories";
import { useKitLibrary } from "./useKitLibrary";

vi.mock("../api/kits", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/kits")>()),
  loadKits: vi.fn(),
  downloadKitFile: vi.fn(),
}));

const load = vi.mocked(api.loadKits);
const download = vi.mocked(api.downloadKitFile);

function GuestAwareSection() {
  const hosted = useDawStore((state) => state.guestMode === null);
  const library = useKitLibrary(hosted);
  return <KitLibrary library={library} />;
}

function Section({ omitWhenEmpty = false }: { omitWhenEmpty?: boolean }) {
  const library = useKitLibrary(true);
  return <KitLibrary library={library} omitWhenEmpty={omitWhenEmpty} />;
}

const FILE = { blob: new Blob(["zip"]), filename: "show-kit.sharecutkit" };

beforeEach(() => {
  load.mockReset().mockResolvedValue(KITS);
  download.mockReset().mockResolvedValue(FILE);
  vi.stubGlobal(
    "matchMedia",
    vi.fn(() => ({
      matches: false,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    })),
  );
  URL.createObjectURL = vi.fn(() => "blob:kit");
  URL.revokeObjectURL = vi.fn();
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  useDawStore.setState({
    guestMode: null,
    statusAnnouncement: "",
    feedbackToast: null,
  });
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  Reflect.deleteProperty(navigator, "canShare");
  Reflect.deleteProperty(navigator, "share");
});

async function ready() {
  const view = render(<Section />);
  await screen.findByText("Show Kit");
  return view;
}

describe("KitLibrary", () => {
  it("lists each kit with its name, version tag and entry count", async () => {
    await ready();
    const list = screen.getByRole("list", { name: "Saved kits" });
    expect(within(list).getAllByRole("listitem")).toHaveLength(4);
    const show = screen.getByText(HEALTHY.name).closest("li") as HTMLElement;
    expect(within(show).getByText("v1")).toBeVisible();
    expect(within(show).getByText("2 segments")).toBeVisible();
    const summer = screen
      .getByText(MULTI_VERSION.name)
      .closest("li") as HTMLElement;
    expect(within(summer).getByText("1 segment")).toBeVisible();
    expect(within(summer).getByText("v3 · 3 versions")).toBeVisible();
  });

  it("keeps an unusable kit listed with a warning chip and the server's problem, and offers no export", async () => {
    await ready();
    const row = screen.getByText(UNUSABLE.name).closest("li") as HTMLElement;
    expect(
      within(row).getByText("Can't be added to an episode yet"),
    ).toBeVisible();
    expect(within(row).getByText(UNUSABLE.problem as string)).toBeVisible();
    expect(
      within(row).getByText(
        "It can't be exported until its segments are back in the library.",
      ),
    ).toBeVisible();
    expect(within(row).queryByRole("button")).toBeNull();
  });

  it("names a damaged kit plainly, shows its id and problem, and offers no actions", async () => {
    await ready();
    const row = screen.getByText(DAMAGED.id).closest("li") as HTMLElement;
    expect(within(row).getByText("Unreadable kit")).toBeVisible();
    expect(within(row).getByText("Can't be read")).toBeVisible();
    expect(within(row).getByText(DAMAGED.problem)).toBeVisible();
    expect(within(row).queryByRole("button")).toBeNull();
    expect([...row.children].map((el) => el.className)).toEqual([
      "kit-main",
      "kit-warn",
    ]);
  });

  it("names the section and its list differently", async () => {
    await ready();
    expect(screen.getByRole("region", { name: "Kits" })).toBeVisible();
    expect(screen.queryAllByRole("list", { name: "Kits" })).toHaveLength(0);
    expect(screen.getByRole("list", { name: "Saved kits" })).toBeVisible();
  });

  it("exports through More once and announces the saved file", async () => {
    const user = userEvent.setup();
    await ready();
    await user.click(
      screen.getByRole("button", { name: "More actions for Show Kit" }),
    );
    await user.click(
      await screen.findByRole("menuitem", { name: "Export as file" }),
    );
    await waitFor(() =>
      expect(useDawStore.getState().statusAnnouncement).toBe(
        "Saved show-kit.sharecutkit",
      ),
    );
    expect(download).toHaveBeenCalledTimes(1);
    expect(download).toHaveBeenCalledWith(HEALTHY.id, expect.any(AbortSignal));
  });

  it("ignores a second export while one is running", async () => {
    const user = userEvent.setup();
    const pending = deferred<typeof FILE>();
    download.mockReturnValueOnce(pending.promise);
    await ready();
    for (const name of ["Show Kit", "Summer series"]) {
      await user.click(
        screen.getByRole("button", { name: `More actions for ${name}` }),
      );
      await user.click(
        await screen.findByRole("menuitem", { name: "Export as file" }),
      );
    }
    expect(download).toHaveBeenCalledTimes(1);
    pending.resolve(FILE);
  });

  async function exportShowKit(user: ReturnType<typeof userEvent.setup>) {
    await user.click(
      screen.getByRole("button", { name: "More actions for Show Kit" }),
    );
    await user.click(
      await screen.findByRole("menuitem", { name: "Export as file" }),
    );
  }

  it("shows the server's words once, in one alert, when the export fails", async () => {
    const user = userEvent.setup();
    download.mockRejectedValue(new Error("The disk is full."));
    await ready();
    await exportShowKit(user);
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("The disk is full.");
    expect(screen.getAllByRole("alert")).toHaveLength(1);
    expect(useDawStore.getState().statusAnnouncement).not.toContain(
      "The disk is full.",
    );
    expect(useDawStore.getState().feedbackToast).toBeNull();
    expect(load).toHaveBeenCalledTimes(1);
  });

  it("keeps an unrelated newer toast when a kit export fails", async () => {
    const user = userEvent.setup();
    const pending = deferred<typeof FILE>();
    download.mockReturnValueOnce(pending.promise);
    await ready();
    await exportShowKit(user);
    expect(useDawStore.getState().feedbackToast?.message).toBe(
      "Preparing Show Kit to export…",
    );
    act(() => useDawStore.getState().announceStatus("Saved another change."));
    pending.reject(new Error("The disk is full."));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("The disk is full.");
    expect(useDawStore.getState().feedbackToast?.message).toBe(
      "Saved another change.",
    );
  });

  it("disables Export as file while kits are reloading and re-enables once settled", async () => {
    const user = userEvent.setup();
    function ReloadableSection() {
      const library = useKitLibrary(true);
      return (
        <>
          <button type="button" onClick={library.reload}>
            Reload kits
          </button>
          <KitLibrary library={library} />
        </>
      );
    }
    render(<ReloadableSection />);
    await screen.findByText("Show Kit");

    const reloading = deferred<typeof KITS>();
    load.mockReturnValueOnce(reloading.promise);
    await user.click(screen.getByRole("button", { name: "Reload kits" }));

    await user.click(
      screen.getByRole("button", { name: "More actions for Show Kit" }),
    );
    const item = await screen.findByRole("menuitem", {
      name: "Export as file",
    });
    expect(item).toHaveAttribute("aria-disabled", "true");
    expect(item).toHaveAccessibleDescription("Updating the kits.");
    await user.click(item);
    expect(download).not.toHaveBeenCalled();

    await act(async () => reloading.resolve(KITS));
    await waitFor(() =>
      expect(
        screen.getByRole("menuitem", { name: "Export as file" }),
      ).not.toHaveAttribute("aria-disabled"),
    );
    await user.click(screen.getByRole("menuitem", { name: "Export as file" }));
    await waitFor(() => expect(download).toHaveBeenCalledTimes(1));
  });

  it.each([
    [404, "kit_unknown", "That kit is not in the library."],
    [
      409,
      "kit_segment_missing",
      "1 segment of this kit is not in the library.",
    ],
  ])(
    "shows a %i answer and reads the list again",
    async (status, code, message) => {
      const user = userEvent.setup();
      download.mockRejectedValue(new ApiError(message, code, status));
      await ready();
      load.mockResolvedValue([{ ...HEALTHY, usable: false, missing: 1 }]);
      await exportShowKit(user);
      expect(await screen.findByRole("alert")).toHaveTextContent(message);
      await waitFor(() => expect(load).toHaveBeenCalledTimes(2));
      const row = (await screen.findByText(HEALTHY.name)).closest(
        "li",
      ) as HTMLElement;
      await waitFor(() => expect(within(row).queryByRole("button")).toBeNull());
    },
  );

  it("shows neither the note nor the warning chip on a healthy, usable row", async () => {
    await ready();
    const row = screen.getByText(HEALTHY.name).closest("li") as HTMLElement;
    expect(within(row).queryByText(/can't be exported/i)).toBeNull();
    expect(
      within(row).queryByText("Can't be added to an episode yet"),
    ).toBeNull();
    expect(row).not.toHaveAttribute("data-unusable");
    expect(
      within(row).getByRole("button", { name: "More actions for Show Kit" }),
    ).toBeVisible();
  });

  it("offers no export for a kit that is not usable even when no segment is missing", async () => {
    load.mockResolvedValue([HEALTHY, UNREADABLE]);
    render(<Section />);
    const row = (await screen.findByText(UNREADABLE.name)).closest(
      "li",
    ) as HTMLElement;
    expect(
      within(row).getByText("Can't be added to an episode yet"),
    ).toBeVisible();
    expect(within(row).getByText(UNREADABLE.problem as string)).toBeVisible();
    expect(
      within(row).getByText("It can't be exported until that is fixed."),
    ).toBeVisible();
    expect(within(row).queryByText(/until its segments are back/)).toBeNull();
    expect(within(row).queryByRole("button")).toBeNull();
  });

  it("says Preparing while the file is fetched", async () => {
    const user = userEvent.setup();
    const pending = deferred<typeof FILE>();
    download.mockReturnValueOnce(pending.promise);
    await ready();
    await exportShowKit(user);
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Preparing Show Kit to export…",
    );
    pending.resolve(FILE);
    await waitFor(() =>
      expect(useDawStore.getState().statusAnnouncement).toBe(
        "Saved show-kit.sharecutkit",
      ),
    );
  });

  it("runs a second export after the first, and clears the first failure", async () => {
    const user = userEvent.setup();
    download
      .mockRejectedValueOnce(new Error("The disk is full."))
      .mockResolvedValueOnce(FILE);
    await ready();
    await exportShowKit(user);
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "The disk is full.",
    );
    await exportShowKit(user);
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
    expect(download).toHaveBeenCalledTimes(2);
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Saved show-kit.sharecutkit",
    );
  });

  it("uses a plain message when the failure carries none", async () => {
    const user = userEvent.setup();
    download.mockRejectedValue("nope");
    await ready();
    await exportShowKit(user);
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Couldn't export Show Kit.",
    );
  });

  it("does not read the list again after a server error that says nothing is out of date", async () => {
    const user = userEvent.setup();
    download.mockRejectedValue(
      new ApiError("Out of room.", "kit_no_room", 500),
    );
    await ready();
    await exportShowKit(user);
    expect(await screen.findByRole("alert")).toHaveTextContent("Out of room.");
    expect(load).toHaveBeenCalledTimes(1);
    expect(document.activeElement).not.toBe(
      screen.getByRole("heading", { name: "Kits" }),
    );
  });

  it("moves focus to the section heading when a refused export drops the row", async () => {
    const user = userEvent.setup();
    download.mockRejectedValue(
      new ApiError("That kit is not in the library.", "kit_unknown", 404),
    );
    await ready();
    load.mockResolvedValue([MULTI_VERSION]);
    await exportShowKit(user);
    await screen.findByRole("alert");
    await waitFor(() => expect(load).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(screen.queryByText("Show Kit")).toBeNull());
    expect(screen.getByRole("heading", { name: "Kits" })).toHaveFocus();
  });

  it("keeps the section and its alert on Home when the refused export leaves no kits", async () => {
    const user = userEvent.setup();
    load.mockResolvedValue([HEALTHY]);
    download.mockRejectedValue(
      new ApiError("That kit is not in the library.", "kit_unknown", 404),
    );
    render(<Section omitWhenEmpty />);
    await screen.findByText("Show Kit");
    load.mockResolvedValue([]);
    await exportShowKit(user);
    await waitFor(() => expect(load).toHaveBeenCalledTimes(2));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "That kit is not in the library.",
    );
    expect(screen.getByRole("region", { name: "Kits" })).toBeVisible();
    expect(screen.getByRole("heading", { name: "Kits" })).toHaveFocus();
  });

  it("stops an export when the section goes away", async () => {
    const user = userEvent.setup();
    const pending = deferred<typeof FILE>();
    download.mockReturnValueOnce(pending.promise);
    const { unmount } = await ready();
    await exportShowKit(user);
    const signal = first(download.mock.calls)[1] as AbortSignal;
    expect(signal.aborted).toBe(false);
    unmount();
    expect(signal.aborted).toBe(true);
    pending.reject(new DOMException("aborted", "AbortError"));
  });

  it("does not fall back to download or announce when a pending share fails after unmount", async () => {
    const user = userEvent.setup();
    vi.stubGlobal(
      "matchMedia",
      vi.fn(() => ({
        matches: true,
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
      })),
    );
    const sharePending = deferred<void>();
    const share = vi.fn(() => sharePending.promise);
    Object.assign(navigator, { canShare: () => true, share });
    const { unmount } = await ready();
    await exportShowKit(user);
    await waitFor(() => expect(share).toHaveBeenCalledTimes(1));
    unmount();
    sharePending.reject(new DOMException("no gesture", "NotAllowedError"));
    await Promise.resolve();
    await Promise.resolve();
    expect(HTMLAnchorElement.prototype.click).not.toHaveBeenCalled();
    expect(URL.createObjectURL).not.toHaveBeenCalled();
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Preparing Show Kit to export…",
    );
  });

  it.each([
    [404, "kit_unknown", "That kit is not in the library."],
    [
      409,
      "kit_segment_missing",
      "1 segment of this kit is not in the library.",
    ],
  ])(
    "moves focus on %i when focus is on document.body, but not when focus moved to another row",
    async (status, code, message) => {
      const user = userEvent.setup();
      const firstPending = deferred<typeof FILE>();
      download.mockReturnValueOnce(firstPending.promise);
      await ready();
      await exportShowKit(user);
      (document.activeElement as HTMLElement | null)?.blur?.();
      expect(document.activeElement).toBe(document.body);
      firstPending.reject(new ApiError(message, code, status));
      await screen.findByRole("alert");
      expect(screen.getByRole("heading", { name: "Kits" })).toHaveFocus();

      const secondPending = deferred<typeof FILE>();
      download.mockReturnValueOnce(secondPending.promise);
      await exportShowKit(user);
      const otherRowMore = screen.getByRole("button", {
        name: "More actions for Summer series",
      });
      otherRowMore.focus();
      expect(otherRowMore).toHaveFocus();
      secondPending.reject(new ApiError(message, code, status));
      await screen.findByRole("alert");
      expect(otherRowMore).toHaveFocus();
      expect(screen.getByRole("heading", { name: "Kits" })).not.toHaveFocus();
    },
  );

  it("announces the loading state through a status region that is already mounted", async () => {
    const pending = deferred<typeof KITS>();
    load.mockReturnValue(pending.promise);
    render(<Section />);
    const status = screen.getAllByRole("status")[0];
    expect(status).toHaveTextContent("Loading the kits");
    pending.resolve(KITS);
    await screen.findByText("Show Kit");
    expect(screen.getAllByRole("status")[0]).toBe(status);
    expect(status).toBeEmptyDOMElement();
  });

  it("says there are no kits", async () => {
    load.mockResolvedValue([]);
    render(<Section />);
    expect(await screen.findByText(/No kits yet/)).toBeVisible();
  });

  it("is left out on Home when there are no kits and nothing went wrong", async () => {
    load.mockResolvedValue([]);
    const { container } = render(<Section omitWhenEmpty />);
    await waitFor(() => expect(load).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
  });

  it("shows a failed read with Try again on Home, and recovers", async () => {
    const user = userEvent.setup();
    load.mockRejectedValueOnce(new Error("The studio did not answer."));
    render(<Section omitWhenEmpty />);
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "The studio did not answer.",
    );
    await user.click(
      screen.getByRole("button", { name: "Try again to load the kits" }),
    );
    expect(await screen.findByText("Show Kit")).toBeVisible();
  });

  it("renders nothing for a guest", async () => {
    useDawStore.setState({ guestMode: "viewer" });
    const { container } = render(<Section />);
    expect(container).toBeEmptyDOMElement();
  });

  it("never reads the kits for a guest", async () => {
    useDawStore.setState({ guestMode: "viewer" });
    const { container } = render(<GuestAwareSection />);
    expect(container).toBeEmptyDOMElement();
    expect(load).not.toHaveBeenCalled();
  });

  it("is axe-clean", async () => {
    const { container } = await ready();
    await expectNoA11yViolations(container);
  });
});

setProjectAnnotations(preview);

const {
  Populated,
  Unusable,
  Unreadable,
  Damaged,
  Empty,
  LoadFailed,
  Phone,
  Sheet,
} = composeStories(stories);

async function runStory(story: object) {
  const Story = story as ComponentType & {
    args: object;
    play?: (context: object) => unknown;
  };
  for (const arg of Object.values(Story.args))
    (arg as { mockClear?: () => void } | undefined)?.mockClear?.();
  const { container } = render(<Story />);
  await Story.play?.({ canvasElement: container, args: Story.args });
  return container;
}

describe("KitLibrary stories", () => {
  it("lists saved kits with their versions and segments", async () => {
    const canvasElement = await runStory(Populated);
    const canvas = within(canvasElement);
    expect(canvas.getByRole("list", { name: "Saved kits" })).toBeVisible();
    expect(canvas.getByText("v3 · 3 versions")).toBeVisible();
    expect(canvas.getByText("2 segments")).toBeVisible();
  });

  it("explains an unusable kit and offers no actions", async () => {
    const canvasElement = await runStory(Unusable);
    const canvas = within(canvasElement);
    expect(canvas.getByText("Can't be added to an episode yet")).toBeVisible();
    expect(canvas.getByText(UNUSABLE.problem as string)).toBeVisible();
    expect(
      canvas.getByText(
        "It can't be exported until its segments are back in the library.",
      ),
    ).toBeVisible();
    expect(
      canvas.queryByRole("button", { name: "More actions for Launch week" }),
    ).toBeNull();
  });

  it("explains an unreadable kit and keeps actions on the healthy one", async () => {
    const canvasElement = await runStory(Unreadable);
    const canvas = within(canvasElement);
    expect(canvas.getByText(UNREADABLE.problem as string)).toBeVisible();
    expect(
      canvas.getByText("It can't be exported until that is fixed."),
    ).toBeVisible();
    expect(
      canvas.queryByRole("button", { name: "More actions for Bumper set" }),
    ).toBeNull();
    expect(
      canvas.getByRole("button", { name: "More actions for Show Kit" }),
    ).toBeVisible();
  });

  it("names a damaged kit and offers no actions", async () => {
    const canvasElement = await runStory(Damaged);
    const canvas = within(canvasElement);
    expect(canvas.getByText("Unreadable kit")).toBeVisible();
    expect(canvas.getByText("Can't be read")).toBeVisible();
    expect(canvas.getByText(DAMAGED.problem)).toBeVisible();
    expect(
      canvas.queryByRole("button", { name: `More actions for ${DAMAGED.id}` }),
    ).toBeNull();
  });

  it("says there are no kits", async () => {
    const canvasElement = await runStory(Empty);
    expect(within(canvasElement).getByText(/No kits yet/)).toBeVisible();
  });

  it("retries a failed load", async () => {
    const canvasElement = await runStory(LoadFailed);
    await userEvent.click(
      within(canvasElement).getByRole("button", {
        name: "Try again to load the kits",
      }),
    );
    expect(LoadFailed.args.library?.reload).toHaveBeenCalledOnce();
  });

  it("keeps the list on a phone", async () => {
    const canvasElement = await runStory(Phone);
    expect(
      within(canvasElement).getByRole("list", { name: "Saved kits" }),
    ).toBeVisible();
  });

  it("shows the list in the library sheet", async () => {
    await runStory(Sheet);
    const sheet = within(document.body).getByRole("dialog", {
      name: "Segment library",
    });
    expect(
      within(sheet).getByRole("list", { name: "Saved kits" }),
    ).toBeVisible();
  });
});
