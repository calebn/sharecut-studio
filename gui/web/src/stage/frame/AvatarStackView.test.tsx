import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { personIdentitiesOf } from "../../presence/personNames";
import { expectNoA11yViolations } from "../../test/a11y";
import { sessionClient } from "../../test/fixtures";
import type { PresenceUi, SessionClient } from "../../types/session";
import { Menu } from "../../ui/Menu";
import { AvatarStackView } from "./AvatarStackView";
import type { PresenceViewer } from "./personCard";

const NAMES: Record<string, string> = {
  me: "Me",
  a: "Ada",
  b: "Bo",
  c: "Cy",
  d: "Di",
};

const VIEWER: PresenceViewer = {
  stage: "edit",
  durationSec: 3600,
  caps: { guestShare: false, breakpoint: "desktop", role: "host" },
};

function peer(
  client_id: string,
  ui: PresenceUi | null = null,
  playhead?: number,
) {
  return sessionClient({
    client_id,
    meta: {
      display_name: NAMES[client_id],
      color_index: 1,
      ui,
      ...(playhead === undefined
        ? {}
        : { transport: { playhead_sec: playhead, playing: false, rate: 1 } }),
    },
  });
}

function peopleOf(others: readonly SessionClient[], self?: SessionClient) {
  return personIdentitiesOf(self ? [...others, self] : others);
}

function stack(
  props: Partial<React.ComponentProps<typeof AvatarStackView>> = {},
) {
  const onFollow = vi.fn();
  const onUnfollow = vi.fn();
  const onGoTo = vi.fn();
  const others = props.others ?? [peer("a", { tab: "impact" }, 874)];
  const view = render(
    <AvatarStackView
      others={others}
      people={peopleOf(others, props.self)}
      followingClientId={null}
      viewer={VIEWER}
      onFollow={onFollow}
      onUnfollow={onUnfollow}
      onGoTo={onGoTo}
      {...props}
    />,
  );
  return { ...view, onFollow, onUnfollow, onGoTo };
}

describe("AvatarStackView header", () => {
  it("renders nothing when alone", () => {
    const { container } = stack({ others: [] });
    expect(container).toBeEmptyDOMElement();
  });

  it("names a face with where the person is", () => {
    stack();
    const face = screen.getByRole("button", { name: "Ada, Review, 14:34" });
    expect(face).toHaveAttribute("aria-haspopup", "menu");
    expect(face.querySelector(".sys-person-avatar--24")).not.toBeNull();
    expect(face.textContent).toBe("");
  });

  it("badges a person in another stage and not one in the viewer's", () => {
    stack({
      others: [peer("a", { tab: "impact" }), peer("b", { tab: "transcript" })],
    });
    expect(
      screen
        .getByRole("button", { name: /^Ada/ })
        .querySelector(".avatar-face-badge"),
    ).not.toBeNull();
    expect(
      screen
        .getByRole("button", { name: /^Bo/ })
        .querySelector(".avatar-face-badge"),
    ).toBeNull();
  });

  it("shows three faces, then a count for the rest, and who follows you", async () => {
    const { container } = stack({
      others: ["a", "b", "c", "d"].map((id) => peer(id)),
      self: sessionClient({ client_id: "me", followers: 2 }),
    });
    expect(container.querySelectorAll(".avatar-face")).toHaveLength(3);
    expect(screen.getByRole("button", { name: "+1 more" })).toBeTruthy();
    expect(screen.getByLabelText("2 following you")).toBeTruthy();
    await expectNoA11yViolations(container, [
      { id: "label-content-name-mismatch", enabled: true },
    ]);
  });

  it("opens a menu with the person, Follow and Go to", async () => {
    const { onFollow, onGoTo } = stack();
    await userEvent.click(screen.getByRole("button", { name: /^Ada/ }));
    const menu = screen.getByRole("menu", { name: "Ada, Review, 14:34" });
    expect(menu).toHaveTextContent("Review · 14:34");
    await expectNoA11yViolations(menu);
    await userEvent.click(
      within(menu).getByRole("menuitem", { name: "Go to where they are" }),
    );
    expect(onGoTo).toHaveBeenCalledWith("a");
    expect(onFollow).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: /^Ada/ }));
    await userEvent.click(screen.getByRole("menuitem", { name: "Follow" }));
    expect(onFollow).toHaveBeenCalledWith("a");
    expect(screen.queryByRole("menu")).toBeNull();
  });

  it("offers Stop following to the person being followed", async () => {
    const { onFollow } = stack({ followingClientId: "a" });
    await userEvent.click(screen.getByRole("button", { name: /^Ada/ }));
    await userEvent.click(
      screen.getByRole("menuitem", { name: "Stop following" }),
    );
    expect(onFollow).toHaveBeenCalledWith("a");
  });

  it("leaves Go to out when the link cannot open where they are", async () => {
    stack({
      others: [peer("a", { tab: "pipeline" }, 12)],
      viewer: {
        ...VIEWER,
        stage: "review",
        caps: { guestShare: true, breakpoint: "desktop", role: "viewer" },
      },
    });
    await userEvent.click(screen.getByRole("button", { name: /^Ada/ }));
    expect(screen.getByRole("menuitem", { name: "Follow" })).toBeTruthy();
    expect(screen.queryByRole("menuitem", { name: /Go to/ })).toBeNull();
  });

  it("leaves Go to out when there is nowhere to go", async () => {
    stack({ others: [peer("a", { tab: "transcript" })] });
    await userEvent.click(screen.getByRole("button", { name: /^Ada/ }));
    expect(screen.queryByRole("menuitem", { name: /Go to/ })).toBeNull();
  });

  it("says who a person follows instead of a time", () => {
    const rider = sessionClient({
      client_id: "b",
      meta: {
        display_name: "Bo",
        color_index: 2,
        following: "a",
        ui: { tab: "impact" },
      },
    });
    stack({ others: [peer("a", { tab: "impact" }, 5), rider] });
    expect(
      screen.getByRole("button", { name: "Bo, Review, Following Ada" }),
    ).toBeTruthy();
  });

  it("returns focus to the face when Escape closes the menu", async () => {
    stack();
    const face = screen.getByRole("button", { name: /^Ada/ });
    await userEvent.click(face);
    await waitFor(() =>
      expect(screen.getByRole("menuitem", { name: "Follow" })).toHaveFocus(),
    );
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("menu")).toBeNull();
    expect(face).toHaveFocus();
  });

  it("lists the people behind the count with their own rows", async () => {
    const { onFollow } = stack({
      others: ["a", "b", "c", "d"].map((id) => peer(id)),
    });
    await userEvent.click(screen.getByRole("button", { name: "+1 more" }));
    const group = screen.getByRole("group", { name: "Di" });
    await userEvent.click(
      within(group).getByRole("menuitem", { name: "Follow" }),
    );
    expect(onFollow).toHaveBeenCalledWith("d");
  });

  it("gives the phone one face and a count of everyone else", async () => {
    stack({ others: ["a", "b", "c"].map((id) => peer(id)) });
    await userEvent.click(screen.getByRole("button", { name: "+2 more" }));
    const menu = screen.getByRole("menu", { name: "More people" });
    expect(
      within(menu).getAllByRole("menuitem", { name: "Follow" }),
    ).toHaveLength(2);
    expect(within(menu).getByRole("group", { name: "Bo" })).toBeTruthy();
  });
});

describe("AvatarStackView Following pill", () => {
  it("shows the pill and ring for the person followed, and stops on ×", async () => {
    const { onUnfollow, container } = stack({
      others: [peer("a", { tab: "impact" }, 5), peer("b")],
      followingClientId: "a",
    });
    const stop = screen.getByRole("button", { name: "Stop following Ada" });
    expect(stop.closest(".avatar-follow")).toHaveTextContent("Following Ada");
    expect(
      container.querySelectorAll(".avatar-face[data-following]"),
    ).toHaveLength(1);
    expect(screen.getByRole("button", { name: /^Ada/ })).toHaveAttribute(
      "data-following",
    );
    await userEvent.click(stop);
    expect(onUnfollow).toHaveBeenCalledTimes(1);
    await expectNoA11yViolations(container);
  });

  it("puts focus on the followed person's face when × is pressed", async () => {
    const { container } = stack({
      others: [peer("a"), peer("b")],
      followingClientId: "b",
    });
    const face = screen.getByRole("button", { name: /^Bo/ });
    Object.defineProperty(face, "offsetParent", { value: container });
    await userEvent.click(
      screen.getByRole("button", { name: "Stop following Bo" }),
    );
    await waitFor(() => expect(face).toHaveFocus());
  });

  it("puts focus on More people when the followed face is hidden", async () => {
    const { container } = stack({
      others: [peer("a"), peer("b")],
      followingClientId: "b",
    });
    const face = screen.getByRole("button", { name: /^Ada/ });
    const more = screen.getByRole("button", { name: "+1 more" });
    Object.defineProperty(face, "offsetParent", { value: container });
    Object.defineProperty(more, "offsetParent", { value: container });
    await userEvent.click(
      screen.getByRole("button", { name: "Stop following Bo" }),
    );
    await waitFor(() => expect(more).toHaveFocus());
  });

  it("is absent when nobody is followed", () => {
    const { container } = stack();
    expect(container.querySelector(".avatar-follow")).toBeNull();
  });
});

describe("AvatarStackView menu variant", () => {
  it("lists people with Follow and Go to rows, or renders nothing when no one is there", async () => {
    const onFollow = vi.fn();
    const onGoTo = vi.fn();
    const { rerender, container } = render(
      <div role="menu" aria-label="People">
        <AvatarStackView
          variant="menu"
          others={[peer("a", { tab: "impact" }, 9)]}
          people={peopleOf([peer("a", { tab: "impact" }, 9)])}
          followingClientId={null}
          viewer={VIEWER}
          onFollow={onFollow}
          onGoTo={onGoTo}
        />
      </div>,
    );
    expect(screen.getByRole("group", { name: "People" })).toBeTruthy();
    const group = screen.getByRole("group", { name: "Ada, Review, 0:09" });
    expect(group).toHaveTextContent("Review · 0:09");
    await userEvent.click(
      within(group).getByRole("menuitem", { name: "Follow" }),
    );
    expect(onFollow).toHaveBeenCalledWith("a");
    await userEvent.click(
      within(group).getByRole("menuitem", { name: "Go to where they are" }),
    );
    expect(onGoTo).toHaveBeenCalledWith("a");

    rerender(
      <div role="menu" aria-label="People">
        <AvatarStackView
          variant="menu"
          others={[]}
          people={peopleOf([])}
          followingClientId={null}
          onFollow={vi.fn()}
        />
      </div>,
    );
    expect(container.querySelector(".ui-menu-section")).toBeNull();
  });

  it.each(["Follow", "Go to where they are"])(
    "closes the menu that holds it after %s",
    async (row) => {
      const onFollow = vi.fn();
      const onGoTo = vi.fn();
      function Host() {
        const [open, setOpen] = useState(false);
        return (
          <Menu
            open={open}
            onOpenChange={setOpen}
            label="More"
            trigger={(t) => (
              <button type="button" {...t}>
                More
              </button>
            )}
          >
            <AvatarStackView
              variant="menu"
              others={[peer("a", { tab: "impact" }, 9)]}
              people={peopleOf([peer("a", { tab: "impact" }, 9)])}
              followingClientId={null}
              viewer={VIEWER}
              onFollow={onFollow}
              onGoTo={onGoTo}
            />
          </Menu>
        );
      }
      render(<Host />);
      const more = screen.getByRole("button", { name: "More" });
      await userEvent.click(more);
      expect(more).toHaveAttribute("aria-expanded", "true");
      await userEvent.click(screen.getByRole("menuitem", { name: row }));
      expect(onFollow.mock.calls.length + onGoTo.mock.calls.length).toBe(1);
      expect(more).toHaveAttribute("aria-expanded", "false");
    },
  );
});

function linkGuest(
  id: string,
  joined: number,
  link_role: "viewer" | "commenter" | "editor",
  extra: Record<string, unknown> = {},
): SessionClient {
  return sessionClient({
    client_id: id,
    label: "Guest",
    seat: { base: "Guest", n: joined },
    access: { kind: "guest", link_role },
    meta: {
      display_name: "Guest",
      color_index: 3,
      ui: { tab: "impact" },
      transport: { playhead_sec: 23 * 60 + 14, playing: false, rate: 1 },
      ...extra,
    },
  });
}

const GUESTS = [
  linkGuest("g1", 1, "editor"),
  linkGuest("g2", 2, "viewer"),
  linkGuest("g3", 3, "commenter"),
  linkGuest("g4", 4, "commenter"),
];

describe("AvatarStackView link roles", () => {
  it("names each face with its screen-reader name and link role", () => {
    stack({ others: GUESTS.slice(0, 3) });
    expect(
      screen.getByRole("button", { name: "Guest, Editor, Review, 23:14" }),
    ).toBeTruthy();
    expect(
      screen.getByRole("button", { name: "Guest 2, Viewer, Review, 23:14" }),
    ).toBeTruthy();
    expect(
      screen.getByRole("button", { name: "Guest 3, Commenter, Review, 23:14" }),
    ).toBeTruthy();
  });

  it("draws the middot name and the role in the card line", async () => {
    stack({ others: GUESTS.slice(0, 3) });
    await userEvent.click(
      screen.getByRole("button", { name: /^Guest 3, Commenter/ }),
    );
    const menu = screen.getByRole("menu", {
      name: "Guest 3, Commenter, Review, 23:14",
    });
    expect(menu).toHaveTextContent("Guest ·3");
    expect(menu).toHaveTextContent("Commenter · Review · 23:14");
  });

  it("shows the Following pill with the drawn name and stops it by the spoken one", async () => {
    stack({ others: GUESTS.slice(0, 3), followingClientId: "g3" });
    const stop = screen.getByRole("button", { name: "Stop following Guest 3" });
    expect(stop.closest(".avatar-follow")).toHaveTextContent(
      "Following Guest ·3",
    );
  });

  it("hides the drawn pill text from screen readers and speaks the number", () => {
    stack({ others: GUESTS.slice(0, 3), followingClientId: "g3" });
    const pill = screen
      .getByRole("button", { name: "Stop following Guest 3" })
      .closest(".avatar-follow");
    expect(pill?.querySelector(".avatar-follow-text")).toHaveAttribute(
      "aria-hidden",
      "true",
    );
    expect(pill?.querySelector(".sr-only")?.textContent).toBe(
      "Following Guest 3",
    );
  });

  it("draws each face tooltip with the drawn name while the label is spoken", () => {
    stack({ others: GUESTS.slice(0, 3) });
    const face = screen.getByRole("button", { name: /^Guest 3, Commenter/ });
    expect(face.getAttribute("aria-label")).toBe(
      "Guest 3, Commenter, Review, 23:14",
    );
    expect(face.getAttribute("data-tip")).toBe(
      "Guest ·3, Commenter, Review, 23:14",
    );
  });

  it("names the leader a follower follows by the spoken name", () => {
    const rider = linkGuest("g2", 2, "viewer", { following: "g3" });
    stack({
      others: [GUESTS[0] as SessionClient, rider, GUESTS[2] as SessionClient],
    });
    expect(
      screen.getByRole("button", {
        name: "Guest 2, Viewer, Review, Following Guest 3",
      }),
    ).toBeTruthy();
  });

  it("names the people behind the count in the overflow menu", async () => {
    stack({ others: GUESTS });
    await userEvent.click(screen.getByRole("button", { name: "+1 more" }));
    const group = screen.getByRole("group", {
      name: "Guest 4, Commenter, Review, 23:14",
    });
    expect(group).toHaveTextContent("Guest ·4");
    expect(group).toHaveTextContent("Commenter · Review · 23:14");
  });

  it("draws the host and an AI assistant with their role word", () => {
    const host = sessionClient({
      client_id: "h",
      access: { kind: "host" },
      meta: { display_name: "Caleb", color_index: 1, ui: { tab: "impact" } },
    });
    const bot = sessionClient({
      client_id: "b",
      role: "agent",
      access: { kind: "agent" },
      meta: { display_name: "Agent", color_index: 2, ui: { tab: "impact" } },
    });
    stack({ others: [host, bot] });
    expect(
      screen.getByRole("button", { name: "Caleb, Host, Review" }),
    ).toBeTruthy();
    expect(
      screen.getByRole("button", { name: "Agent, AI assistant, Review" }),
    ).toBeTruthy();
  });
});
