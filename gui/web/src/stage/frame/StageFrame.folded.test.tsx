import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { clearRegisteredCommands } from "../../commands/execute";
import { registerDawCommands } from "../../commands/register";
import { useDawStore } from "../../state/dawStore";
import { setChrome } from "../../test/chrome";
import { minimalProject, sessionRoster } from "../../test/fixtures";
import { stubMatchMedia } from "../../test/matchMedia";
import { StageFrame } from "./StageFrame";

// jsdom lays nothing out, so the fold is set by hand: the measurement has its own tests.
const frame = vi.hoisted(() => ({ short: true }));
vi.mock("./useShortFrame", () => ({ useShortFrame: () => frame.short }));

beforeEach(() => {
  frame.short = true;
  stubMatchMedia(true);
  setChrome({ commandPaletteOpen: false });
  clearRegisteredCommands();
  registerDawCommands();
  useDawStore
    .getState()
    .hydrate("share:folded-guest", minimalProject({ comments: [] }));
  useDawStore.setState({
    stage: "review",
    followingClientId: null,
    localClientId: "me",
    sessionClients: sessionRoster([
      {
        client_id: "me",
        role: "viewer",
        last_seen_ns: Date.now() * 1e6,
        meta: { display_name: "Me", color_index: 1 },
      },
      {
        client_id: "host",
        role: "host",
        last_seen_ns: Date.now() * 1e6,
        meta: { display_name: "Maya", color_index: 2 },
      },
    ]),
  });
});

const MENU = /^(More|Stage menu, Review)$/;

function mountGuest(guestMode: "view" | "comment") {
  useDawStore.setState({ guestMode });
  render(
    <StageFrame guestShare>
      {() => (
        <>
          <p>stage body</p>
        </>
      )}
    </StageFrame>,
  );
}

describe("StageFrame in a folded frame", () => {
  it.each(["view", "comment"] as const)(
    "keeps Follow for a %s link, which has no Project menu",
    async (guestMode) => {
      const user = userEvent.setup();
      mountGuest(guestMode);
      expect(screen.queryByRole("button", { name: /Project menu/ })).toBeNull();
      await user.click(screen.getByRole("button", { name: MENU }));
      const maya = await screen.findByRole("group", { name: /^Maya/ });
      await user.click(within(maya).getByRole("menuitem", { name: "Follow" }));
      await waitFor(() =>
        expect(useDawStore.getState().followingClientId).toBe("host"),
      );
    },
  );

  it("shows the Commands and shortcuts button when the frame is not folded", () => {
    frame.short = false;
    mountGuest("view");
    expect(
      screen.getByRole("button", { name: "Commands and shortcuts" }),
    ).toBeInTheDocument();
  });

  it.each(["view", "comment"] as const)(
    "keeps search for a %s link",
    async (guestMode) => {
      const user = userEvent.setup();
      mountGuest(guestMode);
      expect(
        screen.queryByRole("button", { name: "Commands and shortcuts" }),
      ).toBeNull();
      await user.click(screen.getByRole("button", { name: MENU }));
      await user.click(
        await screen.findByRole("menuitem", {
          name: "Commands and shortcuts",
        }),
      );
      await waitFor(() =>
        expect(useDawStore.getState().chrome.commandPaletteOpen).toBe(true),
      );
    },
  );
});
