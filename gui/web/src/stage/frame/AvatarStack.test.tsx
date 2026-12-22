import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { execute } from "../../commands/execute";
import { useDawStore } from "../../state/dawStore";
import { DawProvider } from "../../state/store";
import { expectNoA11yViolations } from "../../test/a11y";
import { minimalProject, sessionRoster } from "../../test/fixtures";
import type { SessionClient } from "../../types/session";
import { AvatarStack } from "./AvatarStack";

vi.mock("../../commands/execute", () => ({
  execute: vi.fn(async () => ({ status: "ok" })),
}));

describe("AvatarStack", () => {
  beforeEach(() => {
    vi.mocked(execute).mockClear();
    useDawStore.getState().hydrate("/tmp/p.json", minimalProject());
  });

  it("shows three others plus overflow and local badge", async () => {
    const { container } = render(
      <DawProvider projectPath="/tmp/p.json" initialProject={minimalProject()}>
        <AvatarStack />
      </DawProvider>,
    );
    act(() => {
      useDawStore.setState({
        localClientId: "me",
        followingClientId: null,
        sessionClients: sessionRoster([
          {
            client_id: "me",
            role: "viewer",
            label: "Me",
            followers: 2,
            last_seen_ns: Date.now() * 1e6,
            meta: { display_name: "Me", color_index: 1 },
          },
          {
            client_id: "a",
            role: "viewer",
            last_seen_ns: Date.now() * 1e6,
            meta: { display_name: "Ada", color_index: 2 },
          },
          {
            client_id: "b",
            role: "agent",
            last_seen_ns: Date.now() * 1e6,
            meta: { display_name: "Agent", color_index: 3 },
          },
          {
            client_id: "c",
            role: "viewer",
            last_seen_ns: Date.now() * 1e6,
            meta: { display_name: "Bo", color_index: 4 },
          },
          {
            client_id: "d",
            role: "viewer",
            last_seen_ns: Date.now() * 1e6,
            meta: { display_name: "Cy", color_index: 5 },
          },
        ]),
      });
    });
    expect(container.querySelectorAll(".avatar-face")).toHaveLength(3);
    expect(screen.getByRole("button", { name: "+1 more" })).toBeTruthy();
    expect(container.querySelector(".ui-avatar-badge")?.textContent).toBe("2");
    expect(screen.getByLabelText("2 following you")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Ada" }));
    await userEvent.click(screen.getByRole("menuitem", { name: "Follow" }));
    expect(execute).toHaveBeenCalledWith("presence.follow", { clientId: "a" });
    await expectNoA11yViolations(container);
  });

  it("renders a People menu list for collapsed chrome", async () => {
    act(() => {
      useDawStore.setState({
        localClientId: "me",
        followingClientId: null,
        sessionClients: sessionRoster([
          {
            client_id: "me",
            role: "viewer",
            last_seen_ns: Date.now() * 1e6,
            meta: { display_name: "Me" },
          },
          {
            client_id: "a",
            role: "viewer",
            last_seen_ns: Date.now() * 1e6,
            meta: { display_name: "Ada", color_index: 2 },
          },
        ]),
      });
    });
    const { container } = render(
      <DawProvider projectPath="/tmp/p.json" initialProject={minimalProject()}>
        <div role="menu" aria-label="People">
          <AvatarStack variant="menu" />
        </div>
      </DawProvider>,
    );
    expect(screen.getByRole("group", { name: "People" })).toBeTruthy();
    expect(screen.getByRole("group", { name: /^Ada/ })).toBeTruthy();
    await userEvent.click(screen.getByRole("menuitem", { name: "Follow" }));
    expect(execute).toHaveBeenCalledWith("presence.follow", { clientId: "a" });
    await expectNoA11yViolations(container);
  });

  it("hides people until the local client id is assigned", () => {
    render(
      <DawProvider projectPath="/tmp/p.json" initialProject={minimalProject()}>
        <AvatarStack />
      </DawProvider>,
    );
    act(() => {
      useDawStore.setState({
        localClientId: null,
        sessionClients: sessionRoster([
          {
            client_id: "guest-token-me",
            role: "viewer",
            last_seen_ns: Date.now() * 1e6,
            meta: {
              display_name: "Me",
              cursor: { t_sec: 1, track_id: "host" },
            },
          },
        ]),
      });
    });
    expect(screen.queryByRole("group", { name: "People here" })).toBeNull();
  });

  it("shows the Following pill and stops from it", async () => {
    render(
      <DawProvider projectPath="/tmp/p.json" initialProject={minimalProject()}>
        <AvatarStack />
      </DawProvider>,
    );
    act(() => {
      useDawStore.setState({
        localClientId: "me",
        followingClientId: "a",
        sessionClients: sessionRoster([
          {
            client_id: "me",
            role: "viewer",
            last_seen_ns: Date.now() * 1e6,
            meta: { display_name: "Me" },
          },
          {
            client_id: "a",
            role: "viewer",
            last_seen_ns: Date.now() * 1e6,
            meta: { display_name: "Ada", color_index: 2 },
          },
        ]),
      });
    });
    await userEvent.click(
      screen.getByRole("button", { name: "Stop following Ada" }),
    );
    expect(execute).toHaveBeenCalledWith("presence.unfollow");
  });

  it("goes to where a person is from their menu", async () => {
    render(
      <DawProvider projectPath="/tmp/p.json" initialProject={minimalProject()}>
        <AvatarStack />
      </DawProvider>,
    );
    act(() => {
      useDawStore.setState({
        localClientId: "me",
        followingClientId: null,
        stage: "edit",
        sessionClients: sessionRoster([
          {
            client_id: "me",
            role: "viewer",
            last_seen_ns: Date.now() * 1e6,
            meta: { display_name: "Me" },
          },
          {
            client_id: "a",
            role: "viewer",
            last_seen_ns: Date.now() * 1e6,
            meta: {
              display_name: "Ada",
              color_index: 2,
              ui: { tab: "impact" },
            },
          },
        ]),
      });
    });
    await userEvent.click(screen.getByRole("button", { name: "Ada, Review" }));
    await userEvent.click(
      screen.getByRole("menuitem", { name: "Go to where they are" }),
    );
    expect(execute).toHaveBeenCalledWith("presence.goTo", { clientId: "a" });
  });

  it("omits the People menu when nobody is followable", () => {
    act(() => {
      useDawStore.setState({
        localClientId: "me",
        followingClientId: null,
        sessionClients: sessionRoster([
          {
            client_id: "me",
            role: "viewer",
            followers: 2,
            last_seen_ns: Date.now() * 1e6,
            meta: { display_name: "Me" },
          },
        ]),
      });
    });
    const { container } = render(
      <DawProvider projectPath="/tmp/p.json" initialProject={minimalProject()}>
        <div role="menu" aria-label="More">
          <AvatarStack variant="menu" />
        </div>
      </DawProvider>,
    );
    expect(screen.queryByRole("group", { name: "People" })).toBeNull();
    expect(container.querySelector(".ui-menu-section")).toBeNull();
  });

  describe("an open People menu", () => {
    const person = (id: string, name: string): SessionClient => ({
      client_id: id,
      role: "viewer",
      last_seen_ns: Date.now() * 1e6,
      meta: { display_name: name, ui: { tab: "impact" } },
    });

    function roster(...ids: [string, string][]) {
      act(() => {
        useDawStore.setState({
          localClientId: "me",
          followingClientId: null,
          stage: "edit",
          sessionClients: sessionRoster([
            person("me", "Me"),
            ...ids.map(([id, name]) => person(id, name)),
          ]),
        });
      });
    }

    function openMenu() {
      return render(
        <DawProvider
          projectPath="/tmp/p.json"
          initialProject={minimalProject()}
        >
          <div role="menu" aria-label="More">
            <AvatarStack variant="menu" />
          </div>
        </DawProvider>,
      );
    }

    const rows = () =>
      screen.getAllByRole("menuitem").map((item) => item.textContent);

    it("keeps a person who leaves in place, marked Left, with rows that do nothing", async () => {
      roster(["a", "Ada"], ["b", "Bo"]);
      const { container } = openMenu();
      const before = screen.getAllByRole("menuitem").length;

      roster(["b", "Bo"]);

      expect(screen.getAllByRole("menuitem")).toHaveLength(before);
      const gone = screen.getByRole("group", { name: /^Ada.*Left$/ });
      expect(screen.getAllByRole("group", { name: /^(Ada|Bo)/ })[0]).toBe(gone);
      for (const item of within(gone).getAllByRole("menuitem")) {
        expect(item).toHaveAttribute("aria-disabled", "true");
        await userEvent.click(item);
      }
      expect(execute).not.toHaveBeenCalled();
      await expectNoA11yViolations(container);
    });

    it("takes a person who left back if they return", () => {
      roster(["a", "Ada"]);
      openMenu();
      roster();
      expect(screen.getByRole("group", { name: /Left$/ })).toBeTruthy();
      roster(["a", "Ada"]);
      expect(screen.queryByRole("group", { name: /Left$/ })).toBeNull();
      expect(
        screen.getByRole("menuitem", { name: "Follow" }),
      ).not.toHaveAttribute("aria-disabled");
    });

    it("adds no rows for a person who arrives, until it is opened again", () => {
      roster(["a", "Ada"]);
      const first = openMenu();
      const before = rows();
      roster(["a", "Ada"], ["b", "Bo"]);
      expect(rows()).toEqual(before);
      first.unmount();
      openMenu();
      expect(screen.getByRole("group", { name: /^Bo/ })).toBeTruthy();
    });

    it("stays without a People section when it opened with nobody else there", () => {
      roster();
      openMenu();
      roster(["a", "Ada"]);
      expect(screen.queryByRole("group", { name: "People" })).toBeNull();
    });

    it("keeps its Go to row, disabled with a reason, when there is nowhere left to go", async () => {
      roster(["a", "Ada"]);
      openMenu();
      const before = screen.getAllByRole("menuitem").length;
      act(() => {
        useDawStore.setState({ stage: "review" });
      });
      expect(screen.getAllByRole("menuitem")).toHaveLength(before);
      const goTo = screen.getByRole("menuitem", {
        name: "Go to where they are",
      });
      expect(goTo).toHaveAttribute("aria-disabled", "true");
      expect(goTo).toHaveAccessibleDescription("Nowhere to go right now.");
      await userEvent.click(goTo);
      expect(execute).not.toHaveBeenCalled();

      act(() => {
        useDawStore.setState({ stage: "edit" });
      });
      expect(goTo).not.toHaveAttribute("aria-disabled");
    });
  });

  it("drops a peer that stops heartbeating with no other store change", () => {
    vi.useFakeTimers({ now: 1_800_000_000_000 });
    try {
      render(
        <DawProvider
          projectPath="/tmp/p.json"
          initialProject={minimalProject()}
        >
          <AvatarStack />
        </DawProvider>,
      );
      act(() => {
        useDawStore.setState({
          localClientId: "me",
          followingClientId: null,
          sessionClients: sessionRoster([
            {
              client_id: "me",
              role: "viewer",
              last_seen_ns: Date.now() * 1e6,
              meta: { display_name: "Me" },
            },
            {
              client_id: "a",
              role: "viewer",
              last_seen_ns: Date.now() * 1e6,
              meta: { display_name: "Ada" },
            },
          ]),
        });
      });
      expect(screen.getByRole("button", { name: "Ada" })).toBeTruthy();
      act(() => {
        vi.advanceTimersByTime(35_000);
      });
      expect(screen.queryByRole("button", { name: "Ada" })).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });
});
