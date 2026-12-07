import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { clearRegisteredCommands, execute } from "../../commands/execute";
import { registerDawCommands } from "../../commands/register";
import { useDawStore } from "../../state/dawStore";
import { DawProvider } from "../../state/store";
import { expectNoA11yViolations } from "../../test/a11y";
import { minimalProject, sampleTrack } from "../../test/fixtures";
import { EditCorner } from "./EditCorner";
import { ToolsSheet } from "./ToolsSheet";
import { TrackColumn } from "./TrackColumn";

const PATH = "/tmp/p.json";
const NAME = { name: "Snap to cut points" };

function mount() {
  const initial = minimalProject({
    tracks: [
      sampleTrack({ id: "host", label: "Host" }),
      sampleTrack({ id: "guest", label: "Guest" }),
    ],
  });
  useDawStore.getState().hydrate(PATH, initial);
  return render(
    <DawProvider projectPath={PATH} initialProject={initial}>
      <TrackColumn />
    </DawProvider>,
  );
}

describe("TrackColumn Snap magnet", () => {
  beforeEach(() => {
    localStorage.clear();
    clearRegisteredCommands();
    registerDawCommands();
    useDawStore.setState({ snapEnabled: true });
  });
  afterEach(() => {
    clearRegisteredCommands();
  });

  it("turns snapping off and on", async () => {
    const user = userEvent.setup();
    mount();
    const snap = screen.getByRole("button", NAME);
    expect(snap).toHaveAttribute("aria-pressed", "true");
    await user.click(snap);
    expect(useDawStore.getState().snapEnabled).toBe(false);
    expect(snap).toHaveAttribute("aria-pressed", "false");
    await user.click(snap);
    expect(useDawStore.getState().snapEnabled).toBe(true);
  });

  it("sits in the corner cell and is the first tab stop of the Tracks group", async () => {
    const user = userEvent.setup();
    mount();
    const snap = screen.getByRole("button", NAME);
    const corner = screen
      .getByRole("group", { name: "Tracks" })
      .querySelector(":scope > .track-headers-chrome");
    expect(snap.parentElement).toBe(corner);
    await user.tab();
    expect(snap).toHaveFocus();
    await user.keyboard(" ");
    expect(useDawStore.getState().snapEnabled).toBe(false);
  });

  it("follows the Clear solo chip and leads the first track in the tab order", async () => {
    const user = userEvent.setup();
    const initial = minimalProject({
      tracks: [
        sampleTrack({ id: "host", label: "Host" }),
        sampleTrack({ id: "guest", label: "Guest" }),
      ],
    });
    useDawStore.getState().hydrate(PATH, initial);
    useDawStore.setState({ soloTracks: { host: true } });
    render(
      <DawProvider projectPath={PATH} initialProject={initial}>
        <TrackColumn showSoloChip />
      </DawProvider>,
    );
    const snap = screen.getByRole("button", NAME);
    const chip = screen.getByRole("button", { name: "Solo on · Clear solo" });
    const firstHeader = screen
      .getByRole("group", { name: "Tracks" })
      .querySelector(".track-column-row button") as HTMLElement;
    await user.tab();
    expect(chip).toHaveFocus();
    await user.tab();
    expect(snap).toHaveFocus();
    await user.tab();
    expect(snap).not.toHaveFocus();
    expect(firstHeader).toBeTruthy();
    expect(
      snap.compareDocumentPosition(firstHeader) &
        Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
  });

  it("follows the command run from the palette", async () => {
    mount();
    const snap = screen.getByRole("button", NAME);
    await act(async () => {
      await execute("view.toggleSnap");
    });
    expect(snap).toHaveAttribute("aria-pressed", "false");
  });

  it("is unavailable without a project, in the loading column too, and takes no tab stop", async () => {
    const user = userEvent.setup();
    useDawStore.setState({ project: null });
    render(<TrackColumn />);
    expect(screen.getByRole("group", { name: "Tracks" })).toHaveAttribute(
      "aria-busy",
      "true",
    );
    const snap = screen.getByRole("button", NAME);
    expect(snap).toBeDisabled();
    await user.tab();
    expect(snap).not.toHaveFocus();
  });

  it("has no accessibility violations", async () => {
    const { container } = mount();
    await expectNoA11yViolations(container);
  });

  it("is gone from the Edit corner, its View popover and the Tools sheet", async () => {
    const user = userEvent.setup();
    const corner = render(<EditCorner />);
    expect(screen.queryByRole("button", NAME)).toBeNull();
    await user.click(screen.getByRole("button", { name: "View options" }));
    expect(
      screen.getByRole("dialog", { name: "View options" }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", NAME)).toBeNull();
    expect(screen.queryByRole("menuitemcheckbox", NAME)).toBeNull();
    corner.unmount();
    useDawStore.setState({ openSheet: "tools" });
    render(<ToolsSheet />);
    expect(screen.queryByRole("button", NAME)).toBeNull();
  });
});
