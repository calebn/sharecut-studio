import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createRef } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clearRegisteredCommands } from "../../commands/execute";
import { registerDawCommands } from "../../commands/register";
import { useDawKeymapListener } from "../../keymap/listener";
import { useDawStore } from "../../state/dawStore";
import { emptyProgramSession } from "../../state/programSessionSlice";
import { sampleTrack } from "../../test/fixtures";
import { showEpisode } from "../../test/videoReframeFixtures";
import { stubViewportShell } from "../../test/viewportShell";
import { editPicture } from "../../video/editPicturePref";
import { EditWorkspace } from "./EditWorkspace";
import { ViewPopover } from "./ViewPopover";

vi.mock("../../panels/EditPicture", () => ({
  EditPicture: () => <p>The picture</p>,
}));

const PATH = "/tmp/edit-picture/episode.sharecut";

function Keys() {
  useDawKeymapListener();
  return null;
}

function open(shell: "desktop" | "tablet", wide = true) {
  stubViewportShell(shell, { wide });
  act(() => useDawStore.setState({ shellBreakpoint: shell }));
}

const popover = () =>
  render(
    <ViewPopover
      anchorRef={createRef<HTMLButtonElement>()}
      panelRef={createRef<HTMLDivElement>()}
      onClose={() => {}}
    />,
  );

describe("the picture's place in Edit", () => {
  beforeEach(() => {
    clearRegisteredCommands();
    registerDawCommands();
    localStorage.clear();
    editPicture.set(true);
    showEpisode(PATH);
    const { project } = useDawStore.getState();
    useDawStore.setState({
      project: project && { ...project, tracks: [sampleTrack()] },
      stage: "edit",
      guestMode: null,
      scriptCollapsed: false,
      scriptFocus: false,
      programSession: emptyProgramSession(PATH),
    });
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    act(() =>
      useDawStore.setState({
        project: null,
        projectPath: "",
        programSession: null,
      }),
    );
  });

  it("is above the Script beside the timeline, and nowhere when they stack", () => {
    open("desktop");
    const { container, unmount } = render(<EditWorkspace />);
    expect(container.querySelector(".edit-script")?.firstElementChild).toBe(
      screen.getByText("The picture"),
    );
    unmount();
    open("tablet", false);
    render(<EditWorkspace />);
    expect(screen.queryByText("The picture")).toBeNull();
  });

  it("goes and comes with Shift+V", async () => {
    const user = userEvent.setup();
    open("desktop");
    render(<Keys />);
    await user.keyboard("{Shift>}V{/Shift}");
    expect(editPicture.get()).toBe(false);
    await user.keyboard("{Shift>}V{/Shift}");
    expect(editPicture.get()).toBe(true);
  });

  it("has a chip in the eye menu where it can show", async () => {
    const user = userEvent.setup();
    open("desktop");
    const { unmount } = popover();
    const chip = screen.getByRole("button", { name: "Picture" });
    expect(chip).toHaveAttribute("aria-pressed", "true");
    await user.click(chip);
    expect(chip).toHaveAttribute("aria-pressed", "false");
    unmount();
    open("tablet", false);
    popover();
    expect(screen.queryByRole("button", { name: "Picture" })).toBeNull();
  });
});
