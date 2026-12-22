import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";
import { clearRegisteredCommands } from "../../commands/execute";
import { registerDawCommands } from "../../commands/register";
import { useDawStore } from "../../state/dawStore";
import { minimalProject, sampleTrack } from "../../test/fixtures";
import { stubViewportShell } from "../../test/viewportShell";
import { EditWorkspace } from "./EditWorkspace";

beforeEach(() => {
  localStorage.clear();
  stubViewportShell("desktop");
  clearRegisteredCommands();
  registerDawCommands();
  useDawStore
    .getState()
    .hydrate("/tmp/focus/p.json", minimalProject({ tracks: [sampleTrack()] }));
  useDawStore.setState({
    stage: "edit",
    guestMode: null,
    scriptCollapsed: false,
    scriptFocus: false,
    editSurface: "lanes",
    openSheet: null,
  });
});

describe("Script focus button", () => {
  it("enters Script focus from the timeline corner and leaves it from the focus bar", async () => {
    const user = userEvent.setup();
    render(<EditWorkspace />);
    const enter = screen.getByRole("button", { name: "Script focus" });
    expect(enter).toHaveAttribute("aria-pressed", "false");
    await user.click(enter);
    expect(useDawStore.getState().scriptFocus).toBe(true);
    const leave = screen.getByRole("button", { name: "Script focus" });
    expect(leave).toHaveAttribute("aria-pressed", "true");
    await user.click(leave);
    expect(useDawStore.getState().scriptFocus).toBe(false);
  });

  it("hands keyboard focus to the replacement button both ways", async () => {
    const user = userEvent.setup();
    render(<EditWorkspace />);
    const button = () => screen.getByRole("button", { name: "Script focus" });
    button().focus();
    await user.keyboard("{Enter}");
    expect(button()).toHaveAttribute("aria-pressed", "true");
    expect(button()).toHaveFocus();
    await user.keyboard("{Enter}");
    expect(button()).toHaveAttribute("aria-pressed", "false");
    expect(button()).toHaveFocus();
  });

  it("is offered even while the Script is hidden", async () => {
    const user = userEvent.setup();
    act(() => useDawStore.setState({ scriptCollapsed: true }));
    render(<EditWorkspace />);
    await user.click(screen.getByRole("button", { name: "Script focus" }));
    expect(useDawStore.getState().scriptFocus).toBe(true);
    expect(document.querySelector(".edit-script")).not.toBeNull();
  });

  it("is not drawn on a phone, which has no side-by-side Script", () => {
    stubViewportShell("phone");
    render(<EditWorkspace />);
    expect(screen.queryByRole("button", { name: "Script focus" })).toBeNull();
  });
});
