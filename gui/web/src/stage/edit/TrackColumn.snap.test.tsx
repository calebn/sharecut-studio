import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { clearRegisteredCommands, execute } from "../../commands/execute";
import { registerDawCommands } from "../../commands/register";
import { useDawStore } from "../../state/dawStore";
import { DawProvider } from "../../state/store";
import { expectNoA11yViolations } from "../../test/a11y";
import { minimalProject, sampleTrack } from "../../test/fixtures";
import { EditCornerView } from "./EditCornerView";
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

  it.each(["fine", "coarse"] as const)(
    "turns snapping off and on from a %s pointer",
    async (pointerKind) => {
      const user = userEvent.setup();
      mount();
      useDawStore.setState({ pointerKind });
      const snap = screen.getByRole("button", NAME);
      expect(snap).toHaveAttribute("aria-pressed", "true");
      await user.click(snap);
      expect(useDawStore.getState().snapEnabled).toBe(false);
      expect(snap).toHaveAttribute("aria-pressed", "false");
      await user.click(snap);
      expect(useDawStore.getState().snapEnabled).toBe(true);
    },
  );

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

  it("follows the command run from the palette", async () => {
    mount();
    const snap = screen.getByRole("button", NAME);
    await act(async () => {
      await execute("view.toggleSnap");
    });
    expect(snap).toHaveAttribute("aria-pressed", "false");
  });

  it("is unavailable without a project, in the loading column too", () => {
    useDawStore.setState({ project: null });
    render(<TrackColumn />);
    expect(screen.getByRole("group", { name: "Tracks" })).toHaveAttribute(
      "aria-busy",
      "true",
    );
    expect(screen.getByRole("button", NAME)).toBeDisabled();
  });

  it("has no accessibility violations", async () => {
    const { container } = mount();
    await expectNoA11yViolations(container);
  });

  it("is gone from the Edit corner", () => {
    render(
      <EditCornerView
        zoom={{ canZoomIn: true, canZoomOut: true }}
        onZoomIn={() => {}}
        onZoomOut={() => {}}
        onFit={() => {}}
        viewOpen={false}
        onToggleView={() => {}}
        onCloseView={() => {}}
      />,
    );
    expect(screen.queryByRole("button", NAME)).toBeNull();
  });
});
