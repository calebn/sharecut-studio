import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "../api/kits";
import type { SegmentListRow } from "../api/segments";
import { DAMAGED, HEALTHY, MULTI_VERSION, segment } from "../segments/fixtures";
import { LIBRARY_CHANGED_EVENT } from "../segments/libraryChanged";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { at, first as firstItem } from "../test/at";
import { deferred } from "../test/deferred";
import { stubViewportShell } from "../test/viewportShell";
import { ApiError } from "../utils/apiError";
import { kit as kitRow } from "./fixtures";
import { KitLibrary } from "./KitLibrary";
import { useKitLibrary } from "./useKitLibrary";

vi.mock("../api/kits", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/kits")>()),
  loadKits: vi.fn(),
  saveKit: vi.fn(),
}));

const loadKits = vi.mocked(api.loadKits);
const saveKit = vi.mocked(api.saveKit);

const OUTRO = segment({
  id: "outro-4d2e",
  name: "Sign off",
  kind: "outro",
  clips: [{ audio: "o.flac", offset_sec: 0, duration_sec: 20 }],
});
const SEGMENTS: SegmentListRow[] = [HEALTHY, MULTI_VERSION, OUTRO, DAMAGED];

let reloadSegments = vi.fn();

function Section({
  rows = SEGMENTS,
  error = null,
}: {
  rows?: SegmentListRow[] | null;
  error?: string | null;
}) {
  const library = useKitLibrary(true);
  return (
    <KitLibrary
      library={library}
      segments={{ rows, error, reload: reloadSegments }}
      omitWhenEmpty
    />
  );
}

const announced = () => useDawStore.getState().statusAnnouncement;

async function openSheet(
  rows?: SegmentListRow[] | null,
  error: string | null = null,
) {
  const user = userEvent.setup();
  const view = render(<Section rows={rows} error={error} />);
  await user.click(await screen.findByRole("button", { name: "New kit" }));
  const dialog = await screen.findByRole("dialog", { name: "New kit" });
  return { user, dialog, view };
}

const add = (user: ReturnType<typeof userEvent.setup>, name: string) =>
  user.click(screen.getByRole("button", { name: `Add ${name}` }));

const entries = (dialog: HTMLElement) =>
  within(
    within(dialog).getByRole("list", { name: "Kit segments" }),
  ).getAllByRole("listitem");

beforeEach(() => {
  stubViewportShell("desktop");
  reloadSegments = vi.fn();
  loadKits.mockReset().mockResolvedValue([kitRow()]);
  saveKit
    .mockReset()
    .mockResolvedValue({ status: "added", id: "new-kit-1", version: 1 });
  useDawStore.setState({ guestMode: null, statusAnnouncement: "" });
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("New kit button", () => {
  it("is in the Kits section for the host", async () => {
    render(<Section />);
    expect(
      await screen.findByRole("button", { name: "New kit" }),
    ).toBeVisible();
    expect(screen.getByText("Show Kit")).toBeVisible();
  });

  it("shows the section on Home with no kits when a segment exists", async () => {
    loadKits.mockResolvedValue([]);
    render(<Section />);
    expect(await screen.findByText(/No kits yet/)).toBeVisible();
    expect(screen.getByRole("button", { name: "New kit" })).toBeVisible();
  });

  it("leaves Home's section out with no kits and no readable segment", async () => {
    loadKits.mockResolvedValue([]);
    render(<Section rows={[DAMAGED]} />);
    await waitFor(() => expect(loadKits).toHaveBeenCalled());
    expect(screen.queryByRole("region", { name: "Kits" })).toBeNull();
  });

  it("is not offered to a guest or without a segment library", async () => {
    useDawStore.setState({ guestMode: "viewer" });
    const { unmount } = render(<Section />);
    expect(screen.queryByRole("button", { name: "New kit" })).toBeNull();
    unmount();
    useDawStore.setState({ guestMode: null });
    function Bare() {
      return <KitLibrary library={useKitLibrary(true)} />;
    }
    render(<Bare />);
    await screen.findByText("Show Kit");
    expect(screen.queryByRole("button", { name: "New kit" })).toBeNull();
  });
});

describe("KitEditorSheet", () => {
  it("opens empty with the name focused and Save off for a reason", async () => {
    const { dialog } = await openSheet();
    await waitFor(() =>
      expect(within(dialog).getByLabelText("Name")).toHaveFocus(),
    );
    expect(
      within(dialog).getByText(/Add the segments this kit puts/),
    ).toBeVisible();
    const save = screen.getByRole("button", { name: "Save kit" });
    expect(save).toBeDisabled();
    expect(save).toHaveAttribute("title", "Add at least one segment.");
    expect(within(dialog).queryByText("Saves a new kit.")).toBeNull();
    await userEvent.type(within(dialog).getByLabelText("Name"), "Weekly");
    expect(within(dialog).getByText("Saves a new kit.")).toBeVisible();
  });

  it("shows what to add on Enter in an empty kit, then saves on Enter after adding a segment", async () => {
    const { user, dialog } = await openSheet();
    const name = within(dialog).getByLabelText("Name");
    await user.type(name, "Weekly");
    fireEvent.keyDown(name, { key: "Enter", isComposing: true });
    fireEvent.keyDown(name, { key: "Enter", keyCode: 229 });
    expect(name).toHaveAccessibleDescription("Saves a new kit.");
    await user.keyboard("{Enter}");

    const guidance = within(dialog).getByText("Add at least one segment.");
    expect(guidance).toHaveAttribute("role", "status");
    expect(guidance).toBeVisible();
    expect(name).toHaveAccessibleDescription("Add at least one segment.");
    expect(name).toHaveFocus();
    expect(
      within(dialog).getByRole("button", { name: "Save kit" }),
    ).toBeDisabled();
    expect(saveKit).not.toHaveBeenCalled();

    await add(user, "Cold open");
    await user.click(name);
    expect(name).toHaveAccessibleDescription("Saves a new kit.");
    await user.keyboard("{Enter}");
    await waitFor(() => expect(saveKit).toHaveBeenCalledOnce());
    expect(saveKit).toHaveBeenCalledWith({
      name: "Weekly",
      entries: [{ segment_id: HEALTHY.id, at: "start" }],
    });
  });

  it("lists readable segments to add, hides the damaged one and says so", async () => {
    const { dialog } = await openSheet();
    const picker = within(dialog).getByRole("list", {
      name: "Segments you can add",
    });
    expect(within(picker).getAllByRole("listitem")).toHaveLength(3);
    expect(within(picker).queryByText("outro-77de")).toBeNull();
    expect(
      within(dialog).getByText("1 segment can't be read and isn't listed."),
    ).toBeVisible();
  });

  it("says what is missing when the library has no segment, or is still loading", async () => {
    const first = await openSheet([]);
    expect(
      within(first.dialog).getByText(/Save a segment from an episode first/),
    ).toBeVisible();
  });

  it("says the library is loading while its rows are null", async () => {
    const { dialog } = await openSheet(null);
    expect(within(dialog).getByText("Loading your segments…")).toBeVisible();
  });

  it("says the segments could not be read, with Try again, instead of loading forever", async () => {
    const { user, dialog } = await openSheet(null, "Studio is offline.");
    expect(within(dialog).queryByText("Loading your segments…")).toBeNull();
    expect(within(dialog).getByRole("alert")).toHaveTextContent(
      "Couldn't load your segments.",
    );
    expect(within(dialog).getByRole("alert")).toHaveTextContent(
      "Studio is offline.",
    );
    await user.click(
      within(dialog).getByRole("button", {
        name: "Try again to load your segments",
      }),
    );
    expect(reloadSegments).toHaveBeenCalledTimes(1);
  });

  it("adds in order with Start for an intro and End for the rest, builds entries from the library", async () => {
    const { user, dialog } = await openSheet();
    await add(user, "Cold open");
    await add(user, "Acme sponsor read");
    await add(user, "Sign off");
    const rows = entries(dialog);
    expect(rows).toHaveLength(3);
    const pressed = (row: HTMLElement) =>
      within(row).getByRole("button", { pressed: true }).textContent;
    expect(rows.map(pressed)).toEqual(["Start", "End", "End"]);
    expect(within(firstItem(rows)).getByText("Cold open")).toBeVisible();
    expect(within(firstItem(rows)).getByText("Intro")).toBeVisible();
    expect(within(firstItem(rows)).getByText("0:12")).toBeVisible();
    expect(
      within(dialog).getByText("Added Sign off at position 3."),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save kit" })).toBeEnabled();
  });

  it("lets a segment be added twice and counts it", async () => {
    const { user, dialog } = await openSheet();
    await add(user, "Cold open");
    expect(within(dialog).getByText("In kit (1)")).toBeVisible();
    await add(user, "Cold open");
    expect(within(dialog).getByText("In kit (2)")).toBeVisible();
    expect(entries(dialog)).toHaveLength(2);
  });

  it("moves an entry, announces it and keeps focus on the control that moved it", async () => {
    const { user, dialog } = await openSheet();
    await add(user, "Cold open");
    await add(user, "Acme sponsor read");
    await add(user, "Sign off");
    const down = within(firstItem(entries(dialog))).getByRole("button", {
      name: "Move Cold open down",
    });
    const first = within(firstItem(entries(dialog)));
    const up = first.getByRole("button", { name: "Move Cold open up" });
    // The reason is on the page for a touch or keyboard user, and the button points at it.
    expect(up).toHaveAccessibleDescription("Already first.");
    expect(first.getByText("Already first.")).toBeVisible();
    await user.click(down);
    expect(
      within(dialog).getByText("Moved Cold open to position 2 of 3."),
    ).toBeInTheDocument();
    expect(
      entries(dialog).map(
        (row) => at(within(row).getAllByText(/./), 1).textContent,
      ),
    ).toEqual(["Acme sponsor read", "Cold open", "Sign off"]);
    expect(
      within(at(entries(dialog), 1)).getByRole("button", {
        name: "Move Cold open down",
      }),
    ).toHaveFocus();
    await user.click(
      within(at(entries(dialog), 1)).getByRole("button", {
        name: "Move Cold open down",
      }),
    );
    // At the end the Down button is disabled, so focus goes to Up.
    expect(
      within(at(entries(dialog), 2)).getByRole("button", {
        name: "Move Cold open up",
      }),
    ).toHaveFocus();
    expect(
      within(at(entries(dialog), 2)).getByRole("button", {
        name: "Move Cold open down",
      }),
    ).toHaveAccessibleDescription("Already last.");
    expect(
      within(at(entries(dialog), 2)).getByText("Already last."),
    ).toBeVisible();
  });

  it("removes an entry and puts focus on the next one's Remove", async () => {
    const { user, dialog } = await openSheet();
    await add(user, "Cold open");
    await add(user, "Acme sponsor read");
    await user.click(
      screen.getByRole("button", { name: "Remove Cold open from the kit" }),
    );
    expect(entries(dialog)).toHaveLength(1);
    expect(
      within(dialog).getByText("Removed Cold open from the kit."),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", {
        name: "Remove Acme sponsor read from the kit",
      }),
    ).toHaveFocus();
    await user.click(
      screen.getByRole("button", {
        name: "Remove Acme sponsor read from the kit",
      }),
    );
    expect(within(dialog).getByLabelText("Name")).toHaveFocus();
    expect(screen.getByRole("button", { name: "Save kit" })).toBeDisabled();
  });

  it("warns when a Start entry follows another Start entry, and not after it is changed", async () => {
    const { user, dialog } = await openSheet();
    await add(user, "Cold open");
    await add(user, "Cold open");
    const second = at(entries(dialog), 1);
    expect(
      within(second).getByText(
        "Start entries apply one after another, so Cold open will land ahead of Cold open. Set one of them to End, or leave it if that order is what you want.",
      ),
    ).toBeVisible();
    expect(within(firstItem(entries(dialog))).queryByRole("note")).toBeNull();
    await user.click(within(second).getByRole("button", { name: "End" }));
    expect(within(second).queryByRole("note")).toBeNull();
  });

  it("sends exactly the name and the entries in order, then reveals and announces the new kit", async () => {
    loadKits.mockResolvedValueOnce([kitRow()]);
    const { user, dialog } = await openSheet();
    await add(user, "Sign off");
    await add(user, "Cold open");
    await user.click(
      within(at(entries(dialog), 1)).getByRole("button", {
        name: "Move Cold open up",
      }),
    );
    loadKits.mockResolvedValue([
      kitRow(),
      kitRow({ id: "new-kit-1", name: "Weekly", entries: 2 }),
    ]);
    await user.type(within(dialog).getByLabelText("Name"), "  Weekly ");
    await user.click(screen.getByRole("button", { name: "Save kit" }));
    expect(saveKit).toHaveBeenCalledTimes(1);
    expect(firstItem(saveKit.mock.calls)[0]).toEqual({
      name: "Weekly",
      entries: [
        { segment_id: "intro-9f3a", at: "start" },
        { segment_id: "outro-4d2e", at: "end" },
      ],
    });
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "New kit" })).toBeNull(),
    );
    expect(announced()).toBe("Saved the kit Weekly with 2 segments.");
    const row = (await screen.findByText("Weekly")).closest(
      "li",
    ) as HTMLElement;
    expect(row).toHaveAttribute("data-new");
    await waitFor(() => expect(row).toHaveFocus());
    expect(screen.getByText("Show Kit").closest("li")).not.toHaveAttribute(
      "data-new",
    );
  });

  it("pins each entry independently and follows Latest again after switching back", async () => {
    const { user, dialog } = await openSheet();
    await add(user, "Acme sponsor read");
    await add(user, "Acme sponsor read");
    await add(user, "Cold open");
    const choose = (position: number, name = "Acme sponsor read") =>
      within(dialog).getByRole("combobox", {
        name: `Version for ${name}, entry ${position}`,
      });
    expect(choose(1)).toHaveValue("");
    expect(choose(2)).toHaveValue("");
    await user.selectOptions(choose(1), "1");
    expect(
      firstItem(entries(dialog)).querySelector(".kit-meta"),
    ).not.toBeInTheDocument();
    expect(choose(2)).toHaveValue("");
    await user.selectOptions(choose(2), "3");
    await user.selectOptions(choose(2), "");
    await user.selectOptions(choose(3, "Cold open"), "1");
    await user.click(
      within(at(entries(dialog), 2)).getByRole("button", {
        name: "Move Cold open up",
      }),
    );
    expect(choose(1)).toHaveValue("1");
    expect(choose(2, "Cold open")).toHaveValue("1");
    expect(choose(3)).toHaveValue("");
    await user.type(within(dialog).getByLabelText("Name"), "Pinned kit");
    await user.click(within(dialog).getByRole("button", { name: "Save kit" }));
    await waitFor(() =>
      expect(saveKit).toHaveBeenCalledWith({
        name: "Pinned kit",
        entries: [
          { segment_id: MULTI_VERSION.id, at: "end", version: 1 },
          { segment_id: HEALTHY.id, at: "start", version: 1 },
          { segment_id: MULTI_VERSION.id, at: "end" },
        ],
      }),
    );
  });

  it("keeps a missing pin visible and blocks Save until a version can be checked and chosen", async () => {
    const { user, dialog, view } = await openSheet();
    await add(user, "Acme sponsor read");
    const select = () =>
      within(dialog).getByRole("combobox", {
        name: "Version for Acme sponsor read, entry 1",
      });
    await user.selectOptions(select(), "1");
    await user.type(within(dialog).getByLabelText("Name"), "Pinned kit");
    const save = within(dialog).getByRole("button", { name: "Save kit" });
    view.rerender(<Section rows={null} />);
    expect(save).toBeDisabled();
    expect(save).toHaveAttribute(
      "title",
      "Load the segment library to check these versions.",
    );
    view.rerender(<Section rows={[{ ...MULTI_VERSION, versions: [2, 3] }]} />);
    expect(select()).toHaveValue("1");
    expect(select()).toHaveAccessibleDescription(
      "Version 1 is no longer available. Choose another version or Latest.",
    );
    expect(save).toBeDisabled();
    await user.click(save);
    expect(saveKit).not.toHaveBeenCalled();
    await user.selectOptions(select(), "2");
    expect(save).toBeEnabled();
    expect(select()).toHaveValue("2");
  });

  it("strips U+001C-001F and U+0085 like Python str.strip(), and refuses names with only those characters", async () => {
    const { user, dialog } = await openSheet();
    await add(user, "Cold open");
    const input = within(dialog).getByLabelText("Name");
    fireEvent.change(input, {
      target: { value: "\u001c\u001d\u001e\u001f\u0085" },
    });
    await user.click(screen.getByRole("button", { name: "Save kit" }));
    expect(saveKit).not.toHaveBeenCalled();
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "Enter a name for the kit.",
    );

    fireEvent.change(input, {
      target: { value: "\u001c\u001f Weekly \u001e\u0085" },
    });
    await user.click(screen.getByRole("button", { name: "Save kit" }));
    await waitFor(() => expect(saveKit).toHaveBeenCalledOnce());
    expect(firstItem(saveKit.mock.calls)[0].name).toBe("Weekly");
    expect(announced()).toBe("Saved the kit Weekly with 1 segment.");
  });

  it("says a same-name save made a new version, and an identical one changed nothing", async () => {
    const { user, dialog } = await openSheet();
    await add(user, "Cold open");
    await user.type(within(dialog).getByLabelText("Name"), "Show Kit");
    expect(
      within(dialog).getByText(
        "Saves to the existing kit Show Kit if anything changed. The earlier version is kept.",
      ),
    ).toBeVisible();
    saveKit.mockResolvedValue({
      status: "new_version",
      id: "show-kit-1a2b3c4d",
      version: 2,
    });
    await user.click(screen.getByRole("button", { name: "Save kit" }));
    await waitFor(() =>
      expect(announced()).toBe(
        "Saved a new version of Show Kit (v2). The earlier version is kept.",
      ),
    );
  });

  it("reports unchanged without a new row", async () => {
    saveKit.mockResolvedValue({
      status: "unchanged",
      id: "show-kit-1a2b3c4d",
      version: 1,
    });
    const { user, dialog } = await openSheet();
    await add(user, "Cold open");
    await user.type(within(dialog).getByLabelText("Name"), "Show Kit");
    await user.click(screen.getByRole("button", { name: "Save kit" }));
    await waitFor(() =>
      expect(announced()).toBe(
        "Show Kit already has these segments. Nothing changed.",
      ),
    );
  });

  it("warns that a name differing only in case makes a separate kit", async () => {
    const { user, dialog } = await openSheet();
    await user.type(within(dialog).getByLabelText("Name"), "show kit");
    expect(
      within(dialog).getByText(
        "A kit called Show Kit exists. This saves a separate kit.",
      ),
    ).toBeVisible();
  });

  it("shows a name problem after the field is left or Save is pressed, and saves nothing", async () => {
    const { user, dialog } = await openSheet();
    await add(user, "Cold open");
    const name = within(dialog).getByLabelText("Name");
    await user.type(name, "!!!");
    expect(
      within(dialog).queryByText(/at least one letter, digit or symbol/),
    ).toBeNull();
    await user.tab();
    expect(
      await within(dialog).findByText(
        "Use at least one letter, digit or symbol.",
      ),
    ).toBeVisible();
    expect(name).toHaveAttribute("aria-invalid", "true");
    await user.clear(name);
    await user.click(screen.getByRole("button", { name: "Save kit" }));
    expect(
      await within(dialog).findByText("Enter a name for the kit."),
    ).toBeVisible();
    expect(name).toHaveFocus();
    expect(saveKit).not.toHaveBeenCalled();
  });

  it("keeps the sheet open on a refusal and reads the segments again for a missing one", async () => {
    saveKit.mockRejectedValue(
      new ApiError(
        "1 segment of this kit is not in the library",
        "kit_segment_missing",
        409,
      ),
    );
    const { user, dialog } = await openSheet();
    await add(user, "Cold open");
    await user.type(within(dialog).getByLabelText("Name"), "Weekly");
    await user.click(screen.getByRole("button", { name: "Save kit" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "1 segment of this kit is not in the library",
    );
    expect(reloadSegments).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("dialog", { name: "New kit" })).toBeVisible();
    expect(entries(dialog)).toHaveLength(1);
    expect(screen.getByRole("button", { name: "Save kit" })).toBeEnabled();
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Save kit" })).toHaveFocus(),
    );
  });

  it("returns focus to the name field when the studio refuses the name", async () => {
    saveKit.mockRejectedValue(new ApiError("x", "kit_name_invalid", 422));
    const { user, dialog } = await openSheet();
    await add(user, "Cold open");
    await user.type(within(dialog).getByLabelText("Name"), "Weekly");
    await user.click(screen.getByRole("button", { name: "Save kit" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "A kit name needs at least one letter, digit or symbol.",
    );
    await waitFor(() =>
      expect(within(dialog).getByLabelText("Name")).toHaveFocus(),
    );
  });

  it("flags an entry whose segment left the library and blocks Save until it is removed", async () => {
    const { user, dialog, view } = await openSheet();
    await add(user, "Cold open");
    await add(user, "Sign off");
    await user.type(within(dialog).getByLabelText("Name"), "Weekly");
    view.rerender(<Section rows={[HEALTHY, MULTI_VERSION]} />);
    const rows = entries(dialog);
    expect(within(at(rows, 1)).getByText("A removed segment")).toBeVisible();
    expect(screen.queryByText(/outro-4d2e/)).toBeNull();
    expect(screen.queryByRole("button", { name: /outro-4d2e/ })).toBeNull();
    expect(
      within(at(rows, 1)).getByText(/no longer in the library/),
    ).toBeVisible();
    const save = screen.getByRole("button", { name: "Save kit" });
    expect(save).toBeDisabled();
    expect(save).toHaveAttribute(
      "title",
      "Remove the segments that are no longer in the library.",
    );
    await user.click(
      screen.getByRole("button", {
        name: "Remove A removed segment from the kit",
      }),
    );
    expect(save).toBeEnabled();
  });

  it("sends one save for a double press and holds the controls while it runs", async () => {
    const pending = deferred<{
      status: "added";
      id: string;
      version: number;
    }>();
    saveKit.mockReturnValue(pending.promise);
    const { user, dialog } = await openSheet();
    await add(user, "Cold open");
    await user.type(within(dialog).getByLabelText("Name"), "Weekly");
    const save = screen.getByRole("button", { name: "Save kit" });
    await user.click(save);
    await user.click(save);
    expect(saveKit).toHaveBeenCalledTimes(1);
    expect(await within(dialog).findByText("Saving the kit…")).toBeVisible();
    expect(screen.getByRole("button", { name: "Cancel" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Add Sign off" })).toBeDisabled();
    expect(
      within(dialog).getByRole("combobox", {
        name: "Version for Cold open, entry 1",
      }),
    ).toBeDisabled();
    await user.keyboard("{Escape}");
    expect(screen.getByRole("dialog", { name: "New kit" })).toBeVisible();
    pending.resolve({ status: "added", id: "weekly-1", version: 1 });
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "New kit" })).toBeNull(),
    );
  });

  it("stops adding at 32 entries and says why", async () => {
    const { user, dialog } = await openSheet();
    for (let i = 0; i < 32; i += 1) await add(user, "Sign off");
    expect(entries(dialog)).toHaveLength(32);
    const button = screen.getByRole("button", { name: "Add Cold open" });
    expect(button).toBeDisabled();
    expect(button).toHaveAttribute("title", "A kit holds up to 32 segments.");
    expect(button).toHaveAccessibleDescription(
      "A kit holds up to 32 segments.",
    );
    expect(
      within(dialog).getByText("A kit holds up to 32 segments."),
    ).toBeVisible();
  });

  it("closes on Escape and returns focus to New kit, with a fresh draft next time", async () => {
    const { user, dialog } = await openSheet();
    await add(user, "Cold open");
    await user.type(within(dialog).getByLabelText("Name"), "Draft");
    await user.keyboard("{Escape}");
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "New kit" })).toBeNull(),
    );
    const opener = screen.getByRole("button", { name: "New kit" });
    await waitFor(() => expect(opener).toHaveFocus());
    await user.click(opener);
    const again = await screen.findByRole("dialog", { name: "New kit" });
    expect(within(again).getByLabelText("Name")).toHaveValue("");
    expect(
      within(again).queryByRole("list", { name: "Kit segments" }),
    ).toBeNull();
  });

  it("clears an earlier failure when the sheet is cancelled and opened again", async () => {
    saveKit.mockRejectedValue(new ApiError("x", "kit_busy", 409));
    const { user, dialog } = await openSheet();
    await add(user, "Cold open");
    await user.type(within(dialog).getByLabelText("Name"), "Weekly");
    await user.click(screen.getByRole("button", { name: "Save kit" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "Another action is using the kit library.",
    );
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "New kit" })).toBeNull(),
    );
    await user.click(screen.getByRole("button", { name: "New kit" }));
    const again = await screen.findByRole("dialog", { name: "New kit" });
    expect(within(again).queryByRole("alert")).toBeNull();
    expect(within(again).queryByText(/Another action/)).toBeNull();
  });

  it("does not pull focus to the saved kit on a later Try again after the re-read failed", async () => {
    loadKits.mockReset().mockResolvedValueOnce([kitRow()]);
    const { user, dialog } = await openSheet();
    await add(user, "Cold open");
    await user.type(within(dialog).getByLabelText("Name"), "Weekly");
    loadKits.mockRejectedValueOnce(new Error("offline"));
    await user.click(screen.getByRole("button", { name: "Save kit" }));
    const retry = await screen.findByRole("button", {
      name: "Try again to load the kits",
    });
    loadKits.mockResolvedValue([
      kitRow(),
      kitRow({ id: "new-kit-1", name: "Weekly", entries: 1 }),
    ]);
    retry.focus();
    await user.click(retry);
    const row = (await screen.findByText("Weekly")).closest("li");
    expect(row).not.toHaveFocus();
  });

  it("keeps the section and the open sheet when the last segment goes away", async () => {
    loadKits.mockResolvedValue([]);
    saveKit.mockRejectedValue(
      new ApiError("1 segment is gone.", "kit_segment_missing", 409),
    );
    const { user, dialog, view } = await openSheet();
    await add(user, "Cold open");
    await user.type(within(dialog).getByLabelText("Name"), "Weekly");
    await user.click(screen.getByRole("button", { name: "Save kit" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "1 segment is gone.",
    );
    view.rerender(<Section rows={[DAMAGED]} />);
    expect(screen.getByRole("dialog", { name: "New kit" })).toBeVisible();
    expect(within(dialog).getByRole("alert")).toHaveTextContent(
      "1 segment is gone.",
    );
  });

  it("has no axe violations open with entries", async () => {
    const { user, view } = await openSheet();
    await add(user, "Cold open");
    await add(user, "Cold open");
    await expectNoA11yViolations(view.baseElement);
  });

  it("uses the bottom sheet on a phone", async () => {
    stubViewportShell("phone");
    const { dialog } = await openSheet();
    expect(within(dialog).getByLabelText("Name")).toBeVisible();
    expect(screen.getByRole("button", { name: "Save kit" })).toBeVisible();
  });
});

const SAVED = kitRow({
  id: "weekly-edit",
  name: "Weekly edit",
  version: 2,
  versions: [1, 2],
  entries: 2,
  edit_entries: [
    {
      segment_id: MULTI_VERSION.id,
      at: 12.125,
      version: 1,
      note: "Sponsor note",
    },
    { segment_id: HEALTHY.id, at: "start", version: null, note: "" },
  ],
});

async function openEdit() {
  loadKits.mockResolvedValue([SAVED]);
  const user = userEvent.setup();
  const view = render(<Section />);
  const more = await screen.findByRole("button", {
    name: "More actions for Weekly edit",
  });
  await user.click(more);
  await user.click(await screen.findByRole("menuitem", { name: "Edit kit" }));
  const dialog = await screen.findByRole("dialog", { name: "Edit kit" });
  return { user, view, more, dialog };
}

describe("Edit kit", () => {
  it("prefills exact saved entries and keeps the read-only name; Cancel saves nothing and returns focus", async () => {
    const { user, view, more, dialog } = await openEdit();
    expect(within(dialog).getByLabelText("Name")).toHaveValue("Weekly edit");
    expect(within(dialog).getByLabelText("Name")).toHaveAttribute("readonly");
    expect(within(dialog).getByText(/At 12.125 seconds/)).toBeVisible();
    expect(within(dialog).getByText("Note: Sponsor note")).toBeVisible();
    expect(
      within(dialog).getByRole("combobox", {
        name: "Version for Acme sponsor read, entry 1",
      }),
    ).toHaveValue("1");
    expect(
      within(dialog).getByRole("combobox", {
        name: "Version for Cold open, entry 2",
      }),
    ).toHaveValue("");
    expect(view.container.querySelector(".kit-new-button")).toBeDisabled();
    await expectNoA11yViolations(view.baseElement);
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "Edit kit" })).toBeNull(),
    );
    await waitFor(() => expect(more).toHaveFocus());
    expect(saveKit).not.toHaveBeenCalled();
  });

  it("sends the exact version snapshot even when unchanged and retains notes and numeric placement", async () => {
    const { user } = await openEdit();
    saveKit.mockResolvedValueOnce({
      status: "unchanged",
      id: SAVED.id,
      version: 2,
    });
    await user.click(screen.getByRole("button", { name: "Save kit" }));
    await waitFor(() =>
      expect(saveKit).toHaveBeenCalledWith({
        name: SAVED.name,
        expected_version: 2,
        expected_content_sha256: SAVED.content_sha256,
        entries: [
          {
            segment_id: MULTI_VERSION.id,
            at: 12.125,
            version: 1,
            note: "Sponsor note",
          },
          { segment_id: HEALTHY.id, at: "start", note: "" },
        ],
      }),
    );
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "Edit kit" })).toBeNull(),
    );
    expect(announced()).toMatch(/Nothing changed/);
  });

  it("reorders a snapshot with its notes and pin and only changes placement explicitly", async () => {
    const { user, dialog } = await openEdit();
    await user.click(
      within(firstItem(entries(dialog))).getByRole("button", {
        name: "Move Acme sponsor read down",
      }),
    );
    const row = at(entries(dialog), 1);
    await user.click(within(row).getByRole("button", { name: "End" }));
    saveKit.mockResolvedValueOnce({
      status: "new_version",
      id: SAVED.id,
      version: 3,
    });
    await user.click(screen.getByRole("button", { name: "Save kit" }));
    await waitFor(() =>
      expect(saveKit).toHaveBeenCalledWith({
        name: SAVED.name,
        expected_version: 2,
        expected_content_sha256: SAVED.content_sha256,
        entries: [
          { segment_id: HEALTHY.id, at: "start", note: "" },
          {
            segment_id: MULTI_VERSION.id,
            at: "end",
            version: 1,
            note: "Sponsor note",
          },
        ],
      }),
    );
  });

  it("retains the edited snapshot and blocks Save when a refreshed list has a newer version", async () => {
    const { user, dialog } = await openEdit();
    loadKits.mockResolvedValue([{ ...SAVED, version: 3, versions: [1, 2, 3] }]);
    await act(() => {
      window.dispatchEvent(new Event(LIBRARY_CHANGED_EVENT));
    });
    await waitFor(() =>
      expect(within(dialog).getByRole("alert")).toHaveTextContent(
        "This kit changed.",
      ),
    );
    expect(within(dialog).getByText("Note: Sponsor note")).toBeVisible();
    expect(screen.getByRole("button", { name: "Save kit" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Save kit" }));
    expect(saveKit).not.toHaveBeenCalled();
  });

  it("blocks an obsolete draft when a same-version list row has different saved content", async () => {
    const { dialog } = await openEdit();
    loadKits.mockResolvedValue([{ ...SAVED, content_sha256: "b".repeat(64) }]);
    await act(() => {
      window.dispatchEvent(new Event(LIBRARY_CHANGED_EVENT));
    });
    await waitFor(() =>
      expect(within(dialog).getByRole("alert")).toHaveTextContent(
        "This kit changed.",
      ),
    );
    expect(within(dialog).getByText("Note: Sponsor note")).toBeVisible();
    expect(screen.getByRole("button", { name: "Save kit" })).toBeDisabled();
    expect(saveKit).not.toHaveBeenCalled();
  });

  it("blocks a same-version refresh with a different saved name", async () => {
    const { dialog } = await openEdit();
    loadKits.mockResolvedValue([{ ...SAVED, name: "Updated spelling" }]);
    await act(() => {
      window.dispatchEvent(new Event(LIBRARY_CHANGED_EVENT));
    });
    await waitFor(() =>
      expect(within(dialog).getByRole("alert")).toHaveTextContent(
        "This kit changed.",
      ),
    );
    expect(within(dialog).getByLabelText("Name")).toHaveValue(SAVED.name);
    expect(screen.getByRole("button", { name: "Save kit" })).toBeDisabled();
    expect(saveKit).not.toHaveBeenCalled();
  });

  it("keeps the draft and disables Save if the latest list cannot be checked", async () => {
    const { dialog } = await openEdit();
    loadKits.mockRejectedValueOnce(new Error("List unavailable"));
    await act(() => {
      window.dispatchEvent(new Event(LIBRARY_CHANGED_EVENT));
    });
    await waitFor(() =>
      expect(within(dialog).getByRole("alert")).toHaveTextContent(
        "Couldn't check the latest kit version.",
      ),
    );
    expect(within(dialog).getByText("Note: Sponsor note")).toBeVisible();
    expect(screen.getByRole("button", { name: "Save kit" })).toBeDisabled();
    expect(saveKit).not.toHaveBeenCalled();
  });

  it("holds a stale server refusal visible and requires reopening even after changing a row", async () => {
    const { user, dialog } = await openEdit();
    saveKit.mockRejectedValueOnce(
      new ApiError("Kit changed.", "kit_changed", 409),
    );
    loadKits.mockResolvedValue([{ ...SAVED, version: 3, versions: [1, 2, 3] }]);
    await user.click(screen.getByRole("button", { name: "Save kit" }));
    await waitFor(() =>
      expect(within(dialog).getByRole("alert")).toHaveTextContent(
        "Cancel and reopen",
      ),
    );
    await user.click(
      within(firstItem(entries(dialog))).getByRole("button", { name: "End" }),
    );
    expect(within(dialog).getByRole("alert")).toHaveTextContent(
      "Cancel and reopen",
    );
    expect(screen.getByRole("button", { name: "Save kit" })).toBeDisabled();
    expect(saveKit).toHaveBeenCalledTimes(1);
  });
});
