import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import {
  act,
  createEvent,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { StrictMode, useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import preview from "../../.storybook/preview";
import { ScriptDivider } from "../stage/edit/ScriptDivider";
import { expectNoA11yViolations } from "../test/a11y";
import { expectTip } from "../test/expectTip";
import { FakeResizeObserver, stubResizeObserver } from "../test/resizeObserver";
import { systemCss } from "../test/systemCss";
import { Dialog } from "../ui";
import { AppHeader, type AppHeaderProps } from "./AppHeader";
import * as storyModule from "./AppHeader.stories";
import { ROLES } from "./linkRoles";
import type { SaveIndicatorProps } from "./SaveIndicator";
import { ScrubField } from "./ScrubField";

const SAVE = { state: "saved" } as const;

function setup(props: Partial<AppHeaderProps> = {}) {
  const view = render(<AppHeader title="Episode 14" save={SAVE} {...props} />);
  const again = (next: Partial<AppHeaderProps>) =>
    view.rerender(<AppHeader title="Episode 14" save={SAVE} {...next} />);
  return { ...view, again };
}

const EDIT_CONTROLS = ["Undo", "Redo", "Invite"];
// Invite is the host's alone: even a link that can edit does not get it.
const GUEST_EDIT_CONTROLS = ["Undo", "Redo"];
const EDITORS = ROLES.filter((role) => role.id === "editor");
const READERS = ROLES.filter((role) => role.id !== "editor");

describe("page heading", () => {
  it("names the stage ahead of the title, and only in the hidden h1", () => {
    const { container, again } = setup({ stage: "deliver" });
    const h1 = () => screen.getByRole("heading", { level: 1 });
    expect(h1()).toHaveTextContent(/^Deliver - Episode 14$/);
    expect(container.querySelector(".sys-header-title")).toHaveTextContent(
      /^Episode 14$/,
    );
    again({ stage: "edit" });
    expect(h1()).toHaveTextContent(/^Edit - Episode 14$/);
  });
});

describe("project unavailable title", () => {
  it("marks the header when the project cannot be saved, and only then", () => {
    const { container, again } = setup({
      save: {
        state: "failed",
        failure: "project-unavailable",
        reason: "Missing.",
      },
    });
    const bar = () => container.querySelector(".sys-app-header");
    expect(bar()).toHaveAttribute("data-project-unavailable");
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(
      "Episode 14",
    );
    again({ save: { state: "failed", failure: "unreadable" } });
    expect(bar()).not.toHaveAttribute("data-project-unavailable");
  });

  it("dims the title with a text token, not opacity", () => {
    const css = systemCss();
    const rule =
      /\.sys-app-header\[data-project-unavailable\][^{]*\{([^}]*)\}/.exec(css);
    expect(rule?.[1]).toContain("var(--color-text-secondary)");
    expect(rule?.[1]).not.toContain("opacity");
  });
});

describe("AppHeader save light for a reader", () => {
  const OTHER_STATES: [string, SaveIndicatorProps][] = [
    ["saving", { state: "saving" }],
    ["waiting", { state: "waiting", waiting: 2 }],
    ["offline", { state: "offline", waiting: 1 }],
    ["away", { state: "away" }],
    ["unreachable", { state: "unreachable" }],
    ["unkept", { state: "unkept" }],
    ["failed", { state: "failed", failure: "unreadable" }],
  ];
  const READ_ONLY = ["viewer", "commenter"] as const;

  it.each(READ_ONLY)("gives a %s no light while saved", (role) => {
    const { container } = setup({ guest: { version: "v3", role } });
    expect(container.querySelector(".sys-save-btn")).toBeNull();
  });

  it.each(
    READ_ONLY.flatMap((role) =>
      OTHER_STATES.map(([name, save]) => [role, name, save] as const),
    ),
  )("gives a %s the light and its popover while %s", (role, _name, save) => {
    const { container } = setup({ guest: { version: "v3", role }, save });
    const light = container.querySelector(".sys-save-btn") as HTMLElement;
    expect(light).not.toBeNull();
    fireEvent.click(light);
    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });

  it("keeps the popover and light of an open popover when the state turns saved, then removes the light on close", () => {
    const { container, again } = setup({
      guest: { version: "v3", role: "viewer" },
      save: { state: "waiting", waiting: 2 },
    });
    fireEvent.click(container.querySelector(".sys-save-btn") as HTMLElement);
    again({ guest: { version: "v3", role: "viewer" }, save: SAVE });
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(container.querySelector(".sys-save-btn")).not.toBeNull();
    expect(document.body).not.toHaveFocus();
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(container.querySelector(".sys-save-btn")).toBeNull();
    expect(container.querySelector(".sys-save [role=status]")).not.toBeNull();
    expect(document.body).not.toHaveFocus();
    expect(container.querySelector(".sys-app-header-host")).toContainElement(
      document.activeElement as HTMLElement,
    );
  });

  it("keeps the status region mounted for a reader while saved", () => {
    const { container, again } = setup({
      guest: { version: "v3", role: "viewer" },
    });
    const region = container.querySelector(".sys-save [role=status]");
    expect(region).not.toBeNull();
    again({
      guest: { version: "v3", role: "viewer" },
      save: { state: "waiting", waiting: 1 },
    });
    expect(container.querySelector(".sys-save [role=status]")).toBe(region);
  });
});

describe("AppHeader as a guest", () => {
  it.each(ROLES)(
    "$id: Role chip, version and no project menu",
    ({ id, label }) => {
      setup({ guest: { version: "Rough cut", role: id } });
      expect(
        screen.getByRole("img", { name: new RegExp(`^${label}: `) }),
      ).toBeInTheDocument();
      expect(screen.getByText("Rough cut")).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Project menu" })).toBeNull();
    },
  );

  it("lets the guest's title read from its own side, as the loading header's does", () => {
    setup({ guest: { version: "v3", role: "commenter" } });
    const title = document.querySelector(
      ".sys-header-guest > .sys-header-title",
    );
    expect(title).toHaveAttribute("dir", "auto");
  });

  it.each(EDITORS)("an $id has Undo and Redo but no Invite", ({ id }) => {
    setup({ guest: { version: "v3", role: id } });
    for (const name of GUEST_EDIT_CONTROLS) {
      expect(screen.getByRole("button", { name })).toBeInTheDocument();
    }
    expect(screen.queryByRole("button", { name: "Invite" })).toBeNull();
  });

  it.each(READERS)("a $id has none of the edit controls", ({ id }) => {
    setup({ guest: { version: "v3", role: id } });
    for (const name of EDIT_CONTROLS) {
      expect(screen.queryByRole("button", { name })).toBeNull();
    }
  });

  it.each(ROLES)("a $id keeps the palette", ({ id }) => {
    setup({ guest: { version: "v3", role: id } });
    expect(
      screen.getByRole("button", { name: "Commands and shortcuts" }),
    ).toBeInTheDocument();
  });

  it.each(ROLES)(
    "a $id can change the theme without a Project menu",
    async ({ id }) => {
      const onChange = vi.fn();
      setup({
        guest: { version: "v3", role: id },
        appearance: { value: "system", onChange },
      });
      await userEvent.click(screen.getByRole("button", { name: "Appearance" }));
      await userEvent.click(
        screen.getByRole("menuitemradio", { name: "Dark" }),
      );
      expect(onChange).toHaveBeenCalledWith("dark");
      expect(screen.queryByRole("button", { name: "Project menu" })).toBeNull();
    },
  );

  it("keeps the theme in the Stage menu when the header is compact", async () => {
    const onChange = vi.fn();
    setup({
      compact: true,
      guest: { version: "v3", role: "viewer" },
      appearance: { value: "system", onChange },
    });
    await userEvent.click(screen.getByRole("button", { name: "More" }));
    await userEvent.click(screen.getByRole("menuitemradio", { name: "Light" }));
    expect(onChange).toHaveBeenCalledWith("light");
  });

  it.each(ROLES)(
    "a $id can hide other people's pointers from the same menu",
    async ({ id }) => {
      const onChange = vi.fn();
      setup({
        guest: { version: "v3", role: id },
        appearance: { value: "system", onChange: () => undefined },
        pointers: { show: true, onChange },
      });
      await userEvent.click(screen.getByRole("button", { name: "Appearance" }));
      const row = screen.getByRole("menuitemcheckbox", {
        name: "Show other people's pointers",
      });
      expect(row).toHaveAttribute("aria-checked", "true");
      await userEvent.click(row);
      expect(onChange).toHaveBeenCalledWith(false);
      // A setting of its own: the menu stays open, like the theme radios.
      expect(
        screen.getByRole("menuitemcheckbox", {
          name: "Show other people's pointers",
        }),
      ).toBeInTheDocument();
    },
  );

  it("keeps the pointers row in the Stage menu when the header is compact", async () => {
    const onChange = vi.fn();
    setup({
      compact: true,
      guest: { version: "v3", role: "commenter" },
      appearance: { value: "system", onChange: () => undefined },
      pointers: { show: false, onChange },
    });
    await userEvent.click(screen.getByRole("button", { name: "More" }));
    const row = screen.getByRole("menuitemcheckbox", {
      name: "Show other people's pointers",
    });
    expect(row).toHaveAttribute("aria-checked", "false");
    await userEvent.click(row);
    expect(onChange).toHaveBeenCalledWith(true);
  });

  it("leaves the pointers row to Settings for a host", async () => {
    setup({
      appearance: { value: "system", onChange: () => undefined },
      pointers: { show: true, onChange: () => undefined },
    });
    await userEvent.click(screen.getByRole("button", { name: /Episode 14/ }));
    expect(
      screen.getByRole("menuitemradio", { name: "Dark" }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("menuitemcheckbox", {
        name: "Show other people's pointers",
      }),
    ).toBeNull();
  });

  it("lists the version with its glyph and offers Listen on a new one", async () => {
    const onListen = vi.fn();
    setup({
      guest: {
        version: "Rough cut",
        followsLatest: true,
        role: "commenter",
        update: { id: "v2", label: "Intro fix", onListen },
      },
    });
    await userEvent.click(
      screen.getByRole("button", { name: /New version: Intro fix/ }),
    );
    expect(onListen).toHaveBeenCalledOnce();
  });

  it("is the host, with the edit controls, when it is not a guest", () => {
    setup();
    for (const name of EDIT_CONTROLS) {
      expect(screen.getByRole("button", { name })).toBeInTheDocument();
    }
  });

  it.each([
    ["compact", true, ""],
    ["full", false, "Commenter"],
  ])("the Role chip is %s", (_name, compact, text) => {
    setup({ guest: { version: "v3", role: "commenter", compact } });
    expect(screen.getByRole("img", { name: /^Commenter: / }).textContent).toBe(
      text,
    );
  });

  it.each([false, true])(
    "shows no Role chip, and keeps the version, when the role is not known (compact %s)",
    (compact) => {
      setup({ guest: { version: "Rough cut", compact } });
      for (const { label } of ROLES) {
        expect(
          screen.queryByRole("img", { name: new RegExp(`^${label}: `) }),
        ).toBeNull();
      }
      expect(screen.queryByRole("button", { name: /role/ })).toBeNull();
      expect(screen.getByText("Rough cut")).toBeInTheDocument();
    },
  );

  it("still shows the New version pill, and no Undo or Redo, when the role is not known", () => {
    setup({
      guest: {
        version: "Rough cut",
        followsLatest: true,
        update: { id: "v2", label: "Intro fix", onListen: vi.fn() },
      },
    });
    expect(
      screen.getByRole("button", { name: /New version: Intro fix/ }),
    ).toBeInTheDocument();
    for (const name of GUEST_EDIT_CONTROLS) {
      expect(screen.queryByRole("button", { name })).toBeNull();
    }
  });

  it("shows the hint once and dismisses it", async () => {
    const onDismiss = vi.fn();
    const hint = { text: "You can comment.", shown: true, onDismiss };
    const { again } = setup({
      guest: { version: "v3", role: "commenter", hint },
    });
    expect(screen.getAllByRole("note")).toHaveLength(1);
    await userEvent.click(screen.getByRole("button", { name: "Dismiss hint" }));
    expect(onDismiss).toHaveBeenCalledOnce();
    expect(
      screen.getByRole("button", { name: "Explain Commenter role" }),
    ).toHaveFocus();
    again({
      guest: {
        version: "v3",
        role: "commenter",
        hint: { ...hint, shown: false },
      },
    });
    expect(screen.queryByRole("note")).toBeNull();
  });

  it("reopens a dismissed role explanation from its role control", async () => {
    const onDismiss = vi.fn();
    const hint = { text: "You can comment.", shown: true, onDismiss };
    const { again } = setup({
      guest: { version: "v3", role: "commenter", hint },
    });
    await userEvent.click(screen.getByRole("button", { name: "Dismiss hint" }));
    again({
      guest: {
        version: "v3",
        role: "commenter",
        hint: { ...hint, shown: false },
      },
    });

    const trigger = screen.getByRole("button", {
      name: "Explain Commenter role",
    });
    expect(trigger).toHaveAttribute("aria-haspopup", "dialog");
    await userEvent.click(trigger);

    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveTextContent("You can comment.");
    expect(screen.getByText("You can comment.")).toBeVisible();
    expect(trigger).toHaveAttribute("aria-expanded", "true");
    expect(trigger).toHaveAttribute("aria-controls", dialog.id);

    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(
      screen.getByRole("button", { name: "Explain Commenter role" }),
    ).toHaveFocus();
  });

  it("keeps the first-visit tip passive and does not reopen it on the dismissing activation", async () => {
    const onDismiss = vi.fn();
    setup({
      guest: {
        version: "v3",
        role: "commenter",
        hint: { text: "You can comment.", shown: true, onDismiss },
      },
    });
    const trigger = screen.getByRole("button", {
      name: "Explain Commenter role",
    });
    expect(screen.getByRole("note")).toBeVisible();
    expect(trigger).not.toHaveFocus();

    await userEvent.click(trigger);

    expect(onDismiss).toHaveBeenCalledOnce();
    expect(screen.queryByRole("note")).toBeNull();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(trigger).toHaveFocus();
  });

  it.each([
    ["pointer", async (trigger: HTMLElement) => userEvent.click(trigger)],
    [
      "Enter",
      async (trigger: HTMLElement) => {
        trigger.focus();
        await userEvent.keyboard("{Enter}");
      },
    ],
    [
      "Space",
      async (trigger: HTMLElement) => {
        trigger.focus();
        await userEvent.keyboard(" ");
      },
    ],
  ])(
    "does not rebound into a manual dialog on first %s activation when parent dismissal updates eligibility",
    async (_input, activate) => {
      function ControlledHeader() {
        const [shown, setShown] = useState(true);
        return (
          <AppHeader
            title="Episode"
            guest={{
              version: "v3",
              role: "commenter",
              hint: {
                text: "You can comment.",
                shown,
                onDismiss: () => setShown(false),
              },
            }}
          />
        );
      }

      render(<ControlledHeader />);
      const trigger = screen.getByRole("button", {
        name: "Explain Commenter role",
      });
      await activate(trigger);

      expect(screen.queryByRole("note")).toBeNull();
      expect(screen.queryByRole("dialog")).toBeNull();
    },
  );

  it.each([
    ["Enter", "{Enter}"],
    ["Space", " "],
  ])("opens the manual explanation with %s", async (_name, key) => {
    const user = userEvent.setup();
    setup({
      guest: {
        version: "v3",
        role: "commenter",
        hint: {
          text: "You can comment.",
          shown: false,
          onDismiss: vi.fn(),
        },
      },
    });
    const trigger = screen.getByRole("button", {
      name: "Explain Commenter role",
    });
    trigger.focus();

    await user.keyboard(key);

    expect(screen.getByRole("dialog")).toHaveTextContent("You can comment.");
    await user.keyboard("{Escape}");
    expect(trigger).toHaveFocus();
  });

  it("dismisses an automatic tip outside without stealing focus", async () => {
    const onDismiss = vi.fn();
    const onOutsideClick = vi.fn();
    const user = userEvent.setup();
    render(
      <>
        <button type="button" onClick={onOutsideClick}>
          Outside
        </button>
        <AppHeader
          title="Episode"
          guest={{
            version: "v3",
            role: "commenter",
            hint: { text: "You can comment.", shown: true, onDismiss },
          }}
        />
      </>,
    );
    const outside = screen.getByRole("button", { name: "Outside" });

    await user.click(outside);

    expect(onDismiss).toHaveBeenCalledOnce();
    expect(onOutsideClick).toHaveBeenCalledOnce();
    expect(screen.queryByRole("note")).toBeNull();
    expect(outside).toHaveFocus();
  });

  it("keeps a manual explanation open across eligibility changes", async () => {
    const hint = {
      text: "You can comment.",
      shown: false,
      onDismiss: vi.fn(),
    };
    const { again } = setup({
      guest: { version: "v3", role: "commenter", hint },
    });
    const trigger = screen.getByRole("button", {
      name: "Explain Commenter role",
    });
    await userEvent.click(trigger);
    expect(screen.getByRole("dialog")).toBeVisible();

    again({
      guest: {
        version: "v3",
        role: "commenter",
        hint: { ...hint, shown: true },
      },
    });
    expect(screen.getByRole("dialog")).toBeVisible();
    expect(trigger).toHaveAttribute("aria-expanded", "true");

    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.queryByRole("note")).toBeNull();
    expect(trigger).toHaveFocus();
  });

  it("does not revive an automatic hint when eligibility returns", async () => {
    const hint = { text: "You can comment.", shown: true, onDismiss: vi.fn() };
    const { again } = setup({
      guest: { version: "v3", role: "commenter", hint },
    });
    expect(screen.getByRole("note")).toBeVisible();

    again({
      guest: {
        version: "v3",
        role: "commenter",
        hint: { ...hint, shown: false },
      },
    });
    expect(screen.queryByRole("note")).toBeNull();
    again({
      guest: {
        version: "v3",
        role: "commenter",
        hint: { ...hint, shown: true },
      },
    });

    expect(screen.queryByRole("note")).toBeNull();
    await userEvent.click(
      screen.getByRole("button", { name: "Explain Commenter role" }),
    );
    expect(screen.getByRole("dialog")).toHaveTextContent("You can comment.");
  });

  it("closes a manual explanation outside and leaves focus on the outside target", async () => {
    const user = userEvent.setup();
    const onOutsideClick = vi.fn();
    render(
      <>
        <button type="button" onClick={onOutsideClick}>
          Outside
        </button>
        <AppHeader
          title="Episode"
          guest={{
            version: "v3",
            role: "commenter",
            hint: {
              text: "You can comment.",
              shown: false,
              onDismiss: vi.fn(),
            },
          }}
        />
      </>,
    );
    const trigger = screen.getByRole("button", {
      name: "Explain Commenter role",
    });
    await user.click(trigger);
    expect(screen.getByRole("dialog")).toBeVisible();

    const outside = screen.getByRole("button", { name: "Outside" });
    await user.click(outside);

    expect(screen.queryByRole("dialog")).toBeNull();
    expect(onOutsideClick).toHaveBeenCalledOnce();
    expect(outside).toHaveFocus();
  });

  it.each([true, false])(
    "dismisses outside capture interception (automatic %s)",
    async (automatic) => {
      const user = userEvent.setup();
      const clicked = vi.fn();
      render(
        <>
          <AppHeader
            title="Episode"
            guest={{
              version: "v3",
              role: "editor",
              hint: {
                text: "You can edit.",
                shown: automatic,
                onDismiss: vi.fn(),
              },
            }}
          />
          <button
            type="button"
            onPointerDownCapture={(e) => e.stopPropagation()}
            onClick={clicked}
          >
            Routed outside surface
          </button>
        </>,
      );
      if (!automatic)
        await user.click(
          screen.getByRole("button", { name: "Explain Editor role" }),
        );
      expect(screen.getByRole(automatic ? "note" : "dialog")).toBeVisible();
      await user.click(
        screen.getByRole("button", { name: "Routed outside surface" }),
      );
      expect(clicked).toHaveBeenCalledOnce();
      expect(screen.queryByRole("note")).toBeNull();
      expect(screen.queryByRole("dialog")).toBeNull();
    },
  );

  it("keeps the real Script divider focused after dismissing a manual explanation", async () => {
    const user = userEvent.setup();
    const onResize = vi.fn();
    render(
      <>
        <AppHeader
          title="Episode"
          guest={{
            version: "v3",
            role: "editor",
            hint: { text: "You can edit.", shown: false, onDismiss: vi.fn() },
          }}
        />
        <ScriptDivider widthRem={25} onResize={onResize} onReset={vi.fn()} />
      </>,
    );
    await user.click(
      screen.getByRole("button", { name: "Explain Editor role" }),
    );
    expect(screen.getByRole("dialog")).toBeVisible();
    const divider = screen.getByRole("separator", { name: "Resize Script" });
    const down = createEvent.pointerDown(divider, {
      pointerId: 1,
      pointerType: "mouse",
      button: 0,
    });
    fireEvent(divider, down);
    expect(down.defaultPrevented).toBe(true);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(divider).toHaveFocus();
    const arrow = new KeyboardEvent("keydown", {
      bubbles: true,
      cancelable: true,
      key: "ArrowRight",
    });
    fireEvent(divider, arrow);
    expect(arrow.defaultPrevented).toBe(true);
    expect(onResize).toHaveBeenCalledExactlyOnceWith(24);
  });

  it("does not commit a focused ScrubField draft when its pointer dismisses the explanation", async () => {
    const user = userEvent.setup();
    const onCommit = vi.fn();
    render(
      <>
        <AppHeader
          title="Episode"
          guest={{
            version: "v3",
            role: "editor",
            hint: { text: "You can edit.", shown: false, onDismiss: vi.fn() },
          }}
        />
        <ScrubField label="Outside value" value={1} onCommit={onCommit} />
      </>,
    );
    await user.click(
      screen.getByRole("button", { name: "Explain Editor role" }),
    );
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Close" })).toHaveFocus(),
    );
    const field = screen.getByRole("spinbutton", { name: "Outside value" });
    for (let n = 0; n < 24 && document.activeElement !== field; n++)
      await user.tab();
    expect(field).toHaveFocus();
    await user.keyboard("{Enter}");
    const input = screen.getByRole("textbox", { name: "Outside value" });
    await user.clear(input);
    await user.keyboard("12");
    expect(screen.getByRole("dialog")).toBeVisible();
    expect(onCommit).not.toHaveBeenCalled();
    await user.click(input);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(onCommit).not.toHaveBeenCalled();
    expect(screen.getByRole("textbox", { name: "Outside value" })).toHaveValue(
      "12",
    );
    expect(input).toHaveFocus();
  });

  it("returns focus to the role button after Close activation from outside focus", async () => {
    const user = userEvent.setup();
    render(
      <>
        <AppHeader
          title="Episode"
          guest={{
            version: "v3",
            role: "commenter",
            hint: {
              text: "You can comment.",
              shown: false,
              onDismiss: vi.fn(),
            },
          }}
        />
        <button type="button">Outside action</button>
      </>,
    );
    const trigger = screen.getByRole("button", {
      name: "Explain Commenter role",
    });
    await user.click(trigger);
    const close = screen.getByRole("button", { name: "Close" });
    await waitFor(() => expect(close).toHaveFocus());
    const outside = screen.getByRole("button", { name: "Outside action" });
    for (let n = 0; n < 24 && document.activeElement !== outside; n++)
      await user.tab();
    expect(outside).toHaveFocus();
    expect(screen.getByRole("dialog")).toBeVisible();
    fireEvent.click(close);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(trigger).toHaveFocus();
  });

  it("returns focus to the role button when the manual explanation closes", async () => {
    setup({
      guest: {
        version: "v3",
        role: "commenter",
        hint: {
          text: "You can comment.",
          shown: false,
          onDismiss: vi.fn(),
        },
      },
    });
    const trigger = screen.getByRole("button", {
      name: "Explain Commenter role",
    });
    await userEvent.click(trigger);
    await userEvent.click(screen.getByRole("button", { name: "Close" }));

    expect(screen.queryByRole("dialog")).toBeNull();
    expect(trigger).toHaveFocus();
  });

  it.each(["Close", "Escape"])(
    "returns focus to the role button after manual %s even when another control held focus",
    async (dismiss) => {
      render(
        <>
          <button type="button">Previously focused</button>
          <AppHeader
            title="Episode"
            guest={{
              version: "v3",
              role: "commenter",
              hint: {
                text: "You can comment.",
                shown: false,
                onDismiss: vi.fn(),
              },
            }}
          />
        </>,
      );
      const previous = screen.getByRole("button", {
        name: "Previously focused",
      });
      previous.focus();
      const trigger = screen.getByRole("button", {
        name: "Explain Commenter role",
      });
      fireEvent.click(trigger);
      expect(screen.getByRole("dialog")).toBeVisible();
      expect(trigger).toHaveFocus();

      if (dismiss === "Close") {
        fireEvent.click(screen.getByRole("button", { name: "Close" }));
      } else {
        fireEvent.keyDown(window, { key: "Escape" });
      }
      expect(screen.queryByRole("dialog")).toBeNull();
      expect(trigger).toHaveFocus();
    },
  );

  it("says an automatic hint once even where development runs effects twice", () => {
    const onShown = vi.fn();
    const hint = {
      text: "You can comment.",
      shown: true,
      onDismiss: vi.fn(),
      onShown,
    };
    render(
      <StrictMode>
        <AppHeader
          title="Episode 14"
          save={SAVE}
          guest={{ version: "v3", role: "commenter", hint }}
        />
      </StrictMode>,
    );
    expect(screen.getByRole("note")).toBeVisible();
    expect(onShown).toHaveBeenCalledTimes(1);
  });

  it("starts a fresh hint lifetime when the guest role changes", () => {
    const hint = { text: "Role details.", shown: true, onDismiss: vi.fn() };
    const { again } = setup({
      guest: { version: "v3", role: "commenter", hint },
    });
    expect(screen.getByRole("note")).toBeVisible();

    again({
      guest: {
        version: "v3",
        role: "viewer",
        hint: { ...hint, shown: false },
      },
    });
    expect(screen.queryByRole("note")).toBeNull();
    expect(
      screen.getByRole("button", { name: "Explain Viewer role" }),
    ).toBeInTheDocument();

    again({
      guest: {
        version: "v3",
        role: "commenter",
        hint: { ...hint, shown: true },
      },
    });
    expect(screen.getByRole("note")).toBeVisible();
  });
});

describe("AppHeader first-visit role hint: a press and a key", () => {
  const TEXT = "You can comment and suggest cuts. The host decides.";

  function hintHeader(
    extra: Partial<NonNullable<AppHeaderProps["guest"]>["hint"]> = {},
  ) {
    const onDismiss = vi.fn();
    const reached = vi.fn();
    const view = render(
      <>
        <button type="button" onKeyDown={reached}>
          Outside
        </button>
        <AppHeader
          title="Episode"
          guest={{
            version: "v3",
            role: "commenter",
            hint: { text: TEXT, shown: true, onDismiss, ...extra },
          }}
        />
      </>,
    );
    const trigger = screen.getByRole("button", {
      name: "Explain Commenter role",
    });
    return { ...view, onDismiss, reached, trigger };
  }

  it("closes on a click on its sentence, once, moves no focus and opens no dialog", async () => {
    const { onDismiss, trigger } = hintHeader();
    await userEvent.click(screen.getByText(TEXT));
    expect(onDismiss).toHaveBeenCalledOnce();
    expect(screen.queryByRole("note")).toBeNull();
    expect(trigger).not.toHaveFocus();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(trigger).toHaveAttribute("aria-expanded", "false");
  });

  it("stays up on a pointer or mouse press alone and closes on the click", () => {
    const { onDismiss } = hintHeader();
    const sentence = screen.getByText(TEXT);
    fireEvent.pointerDown(sentence);
    fireEvent.mouseDown(sentence);
    expect(onDismiss).not.toHaveBeenCalled();
    expect(screen.getByRole("note")).toBeVisible();
    fireEvent.click(sentence);
    expect(onDismiss).toHaveBeenCalledOnce();
  });

  it("closes on a click outside that had no pointerdown, once", () => {
    const { onDismiss } = hintHeader();
    fireEvent.click(screen.getByText("Outside"));
    expect(onDismiss).toHaveBeenCalledOnce();
    expect(screen.queryByRole("note")).toBeNull();
  });

  it("closes once on a real press outside, not again on the click that follows", async () => {
    const { onDismiss } = hintHeader();
    await userEvent.click(screen.getByText("Outside"));
    expect(onDismiss).toHaveBeenCalledOnce();
  });

  it("stays up on a wheel over the page", () => {
    const { onDismiss } = hintHeader();
    fireEvent.wheel(document.body);
    expect(onDismiss).not.toHaveBeenCalled();
    expect(screen.getByRole("note")).toBeVisible();
  });

  it("stays up on a letter or an arrow key with focus on the Role button", () => {
    const { onDismiss, trigger } = hintHeader();
    trigger.focus();
    fireEvent.keyDown(trigger, { key: "a" });
    fireEvent.keyDown(trigger, { key: "ArrowRight" });
    expect(onDismiss).not.toHaveBeenCalled();
    expect(screen.getByRole("note")).toBeVisible();
  });

  it("closes on Enter on the Role button", async () => {
    const { onDismiss, trigger } = hintHeader();
    trigger.focus();
    await userEvent.keyboard("{Enter}");
    expect(onDismiss).toHaveBeenCalledOnce();
    expect(screen.queryByRole("note")).toBeNull();
  });

  it("closes on a click on the bubble's own padding", () => {
    const { onDismiss } = hintHeader();
    fireEvent.click(screen.getByRole("note"));
    expect(onDismiss).toHaveBeenCalledOnce();
    expect(screen.queryByRole("note")).toBeNull();
  });

  it("still closes through the X once, and hands focus to the Role button", async () => {
    const { onDismiss, trigger } = hintHeader();
    await userEvent.click(screen.getByRole("button", { name: "Dismiss hint" }));
    expect(onDismiss).toHaveBeenCalledOnce();
    expect(screen.queryByRole("note")).toBeNull();
    expect(trigger).toHaveFocus();
  });

  it("closes on a letter key pressed outside, without stopping it", () => {
    const { onDismiss, reached } = hintHeader();
    const notPrevented = fireEvent.keyDown(screen.getByText("Outside"), {
      key: "l",
    });
    expect(onDismiss).toHaveBeenCalledOnce();
    expect(screen.queryByRole("note")).toBeNull();
    expect(notPrevented).toBe(true);
    expect(reached).toHaveBeenCalledOnce();
  });

  it("closes on Escape pressed outside", () => {
    const { onDismiss } = hintHeader();
    fireEvent.keyDown(document.body, { key: "Escape" });
    expect(onDismiss).toHaveBeenCalledOnce();
    expect(screen.queryByRole("note")).toBeNull();
  });

  it("opens the role's own explanation, not the reminder the bubble carries", async () => {
    const { trigger } = hintHeader({
      kind: "stakes",
      text: "You changed the host's episode.",
      explanation: "You can comment.",
      shown: false,
    });
    await userEvent.click(trigger);
    expect(
      screen.getByRole("dialog", { name: "Commenter role" }),
    ).toHaveTextContent("You can comment.");
    expect(screen.queryByText("You changed the host's episode.")).toBeNull();
  });

  it("stays up on Escape when the header says a nearer thing takes it", () => {
    const { onDismiss } = hintHeader({ escapeYields: () => true });
    fireEvent.keyDown(document.body, { key: "Escape" });
    expect(onDismiss).not.toHaveBeenCalled();
    expect(screen.getByRole("note")).toBeVisible();
    fireEvent.keyDown(screen.getByText("Outside"), { key: "l" });
    expect(onDismiss).toHaveBeenCalledOnce();
  });

  it("closes on Escape with focus on the X and hands focus to the Role button", async () => {
    const { onDismiss, trigger } = hintHeader();
    screen.getByRole("button", { name: "Dismiss hint" }).focus();
    await userEvent.keyboard("{Escape}");
    expect(onDismiss).toHaveBeenCalledOnce();
    expect(screen.queryByRole("note")).toBeNull();
    expect(trigger).toHaveFocus();
  });

  it.each(["Shift", "Control", "Alt", "Meta", "Tab"])(
    "stays up on a %s press on its own",
    (key) => {
      const { onDismiss } = hintHeader();
      fireEvent.keyDown(document.body, { key });
      expect(onDismiss).not.toHaveBeenCalled();
      expect(screen.getByRole("note")).toBeVisible();
    },
  );

  it.each([
    ["Enter", "{Enter}"],
    ["Space", " "],
  ])(
    "closes on %s on the Role button without opening the dialog, and the next opens it",
    async (_name, key) => {
      const { onDismiss, trigger } = hintHeader();
      trigger.focus();
      await userEvent.keyboard(key);
      expect(onDismiss).toHaveBeenCalledOnce();
      expect(screen.queryByRole("note")).toBeNull();
      expect(screen.queryByRole("dialog")).toBeNull();
      await userEvent.keyboard(key);
      expect(screen.getByRole("dialog")).toHaveTextContent(TEXT);
    },
  );

  it.each([
    ["Enter", "{Enter}"],
    ["Space", " "],
  ])(
    "closes on %s on the X, once, with focus on the Role button",
    async (_name, key) => {
      const { onDismiss, trigger } = hintHeader();
      screen.getByRole("button", { name: "Dismiss hint" }).focus();
      await userEvent.keyboard(key);
      expect(onDismiss).toHaveBeenCalledOnce();
      expect(screen.queryByRole("note")).toBeNull();
      expect(trigger).toHaveFocus();
    },
  );

  it("a hint that never showed dismisses on no key", () => {
    const { onDismiss } = hintHeader({ shown: false });
    fireEvent.keyDown(document.body, { key: "l" });
    expect(onDismiss).not.toHaveBeenCalled();
  });

  it("a key after the dismissal does not dismiss again", async () => {
    const { onDismiss } = hintHeader();
    await userEvent.click(screen.getByText(TEXT));
    fireEvent.keyDown(document.body, { key: "l" });
    fireEvent.keyDown(document.body, { key: "Escape" });
    expect(onDismiss).toHaveBeenCalledOnce();
  });
});

describe("AppHeader role explanation dialog", () => {
  it.each([
    ["viewer", "Viewer"],
    ["commenter", "Commenter"],
    ["editor", "Editor"],
  ] as const)("is named %s role", async (role, label) => {
    render(
      <AppHeader
        title="Episode"
        guest={{
          version: "v3",
          role,
          hint: { text: "A sentence.", shown: false, onDismiss: vi.fn() },
        }}
      />,
    );
    await userEvent.click(
      screen.getByRole("button", { name: `Explain ${label} role` }),
    );
    expect(screen.getByRole("dialog", { name: `${label} role` })).toBeVisible();
  });
});

describe("AppHeader second bubble: the Editor's reminder", () => {
  const ROLE_TEXT = "Edit and comment. The host publishes.";
  const STAKES_TEXT =
    "You changed the host's episode, and everyone sees it. Undo takes back only your own step.";

  function editorHeader(hint: NonNullable<AppHeaderProps["guest"]>["hint"]) {
    return {
      title: "Episode",
      guest: { version: "v3", role: "editor" as const, hint },
    };
  }

  it("raises the reminder in the same bubble after the first sentence is dismissed, and says it once", async () => {
    const onShown = vi.fn();
    const onDismiss = vi.fn();
    const { rerender } = render(
      <AppHeader
        {...editorHeader({
          kind: "role",
          text: ROLE_TEXT,
          shown: true,
          onDismiss,
          onShown,
        })}
      />,
    );
    await userEvent.click(screen.getByRole("button", { name: "Dismiss hint" }));
    rerender(
      <AppHeader
        {...editorHeader({
          kind: "role",
          text: ROLE_TEXT,
          shown: false,
          onDismiss,
          onShown,
        })}
      />,
    );
    expect(screen.queryByRole("note")).toBeNull();
    const reminderDismiss = vi.fn();
    const reminderShown = vi.fn();
    rerender(
      <AppHeader
        {...editorHeader({
          kind: "stakes",
          text: STAKES_TEXT,
          shown: true,
          onDismiss: reminderDismiss,
          onShown: reminderShown,
        })}
      />,
    );
    expect(screen.getByRole("note")).toHaveTextContent(STAKES_TEXT);
    expect(reminderShown).toHaveBeenCalledOnce();
    expect(
      screen.getByRole("button", { name: "Explain Editor role" }),
    ).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Dismiss hint" }));
    expect(reminderDismiss).toHaveBeenCalledOnce();
    expect(onDismiss).toHaveBeenCalledOnce();
    rerender(
      <AppHeader
        {...editorHeader({
          kind: "stakes",
          text: STAKES_TEXT,
          shown: false,
          onDismiss: reminderDismiss,
          onShown: reminderShown,
        })}
      />,
    );
    expect(screen.queryByRole("note")).toBeNull();
    expect(reminderShown).toHaveBeenCalledOnce();
  });

  it("swaps the sentence in place when the first one closes while the reminder is already waiting", async () => {
    const onDismiss = vi.fn();
    const { rerender } = render(
      <AppHeader
        {...editorHeader({
          kind: "role",
          text: ROLE_TEXT,
          shown: true,
          onDismiss,
        })}
      />,
    );
    await userEvent.click(screen.getByRole("button", { name: "Dismiss hint" }));
    rerender(
      <AppHeader
        {...editorHeader({
          kind: "stakes",
          text: STAKES_TEXT,
          shown: true,
          onDismiss,
        })}
      />,
    );
    expect(screen.getByRole("note")).toHaveTextContent(STAKES_TEXT);
  });
});

describe("AppHeader reminder with no first-visit sentence", () => {
  const STAKES_TEXT =
    "You changed the host's episode, and everyone sees it. Undo takes back only your own step.";

  it("opens the reminder when it is raised on a page whose first sentence was seen on an earlier visit", () => {
    const onShown = vi.fn();
    const hintOf = (shown: boolean) => ({
      kind: "stakes" as const,
      text: STAKES_TEXT,
      shown,
      onDismiss: vi.fn(),
      onShown,
    });
    const { again } = setup({
      title: "Episode",
      guest: { version: "v3", role: "editor", hint: hintOf(false) },
    });
    expect(screen.queryByRole("note")).toBeNull();
    again({
      title: "Episode",
      guest: { version: "v3", role: "editor", hint: hintOf(true) },
    });
    expect(screen.getByRole("note")).toHaveTextContent(STAKES_TEXT);
    expect(onShown).toHaveBeenCalledOnce();
  });
});

describe("AppHeader first-visit role hint: said once", () => {
  const TEXT = "You can comment and suggest cuts. The host decides.";
  const guestOf = (
    hint: NonNullable<AppHeaderProps["guest"]>["hint"],
  ): AppHeaderProps["guest"] => ({ version: "v3", role: "commenter", hint });

  it("reports itself once when its bubble appears", () => {
    const onShown = vi.fn();
    const hint = { text: TEXT, shown: true, onDismiss: vi.fn(), onShown };
    const { again } = setup({ guest: guestOf(hint) });
    expect(onShown).toHaveBeenCalledOnce();
    again({ guest: guestOf({ ...hint }) });
    expect(onShown).toHaveBeenCalledOnce();
  });

  it("does not report a hint that never shows", () => {
    const onShown = vi.fn();
    setup({
      guest: guestOf({ text: TEXT, shown: false, onDismiss: vi.fn(), onShown }),
    });
    expect(onShown).not.toHaveBeenCalled();
  });

  it("does not report again on its dismissal or when the explanation opens", async () => {
    const onShown = vi.fn();
    const hint = { text: TEXT, shown: true, onDismiss: vi.fn(), onShown };
    const { again } = setup({ guest: guestOf(hint) });
    await userEvent.click(screen.getByRole("button", { name: "Dismiss hint" }));
    again({ guest: guestOf({ ...hint, shown: false }) });
    await userEvent.click(
      screen.getByRole("button", { name: "Explain Commenter role" }),
    );
    expect(screen.getByRole("dialog")).toBeVisible();
    expect(onShown).toHaveBeenCalledOnce();
  });
});

describe("AppHeader Project menu", () => {
  it("keeps Invite, search and the People rows reachable when the header's right side gives way", async () => {
    const user = userEvent.setup();
    const onInvite = vi.fn();
    const onPalette = vi.fn();
    render(
      <AppHeader
        title="Episode"
        onInvite={onInvite}
        onPalette={onPalette}
        menuPeople={<div role="menuitem">Maya · Follow</div>}
      />,
    );
    await user.click(screen.getByRole("button", { name: /Episode/ }));
    expect(
      screen.getByRole("menuitem", { name: "Maya · Follow" }),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("menuitem", { name: "Invite" }));
    expect(onInvite).toHaveBeenCalledTimes(1);
    await user.click(screen.getByRole("button", { name: /Episode/ }));
    await user.click(
      screen.getByRole("menuitem", { name: "Commands and shortcuts" }),
    );
    expect(onPalette).toHaveBeenCalledTimes(1);
  });

  it("ends with Settings, Connect agent and Help, each reported by its row id", async () => {
    const user = userEvent.setup();
    const onMenuCommand = vi.fn();
    render(<AppHeader title="Episode" onMenuCommand={onMenuCommand} />);
    const trigger = screen.getByRole("button", { name: /Episode/ });
    expect(trigger).toHaveAttribute("data-app-menu");
    await user.click(trigger);
    const rows = screen.getAllByRole("menuitem").map((row) => row.textContent);
    expect(rows.slice(-3)).toEqual(["Settings", "Connect agent", "Help"]);
    for (const [name, command] of [
      ["Settings", "settings"],
      ["Connect agent", "agent"],
      ["Help", "help"],
    ]) {
      await user.click(screen.getByRole("menuitem", { name }));
      expect(onMenuCommand).toHaveBeenLastCalledWith(command);
      await user.click(trigger);
    }
  });

  it("has no Project menu on a shared link", () => {
    render(
      <AppHeader
        title="Episode"
        guest={{ version: "Shared link", role: "viewer" }}
        onInvite={() => undefined}
      />,
    );
    expect(screen.queryByRole("button", { name: /Episode/ })).toBeNull();
  });

  it("gives a link that is not the host no Invite, whatever its role", async () => {
    const user = userEvent.setup();
    for (const role of ["editor", "commenter", "viewer"] as const) {
      const { unmount } = render(
        <AppHeader
          title="Episode"
          guest={{ version: "Shared link", role }}
          onInvite={() => undefined}
          onPalette={() => undefined}
          compact
        />,
      );
      expect(screen.queryByRole("button", { name: "Invite" })).toBeNull();
      await user.click(screen.getByRole("button", { name: "More" }));
      expect(screen.queryByRole("menuitem", { name: "Invite" })).toBeNull();
      unmount();
    }
    render(<AppHeader title="Episode" onInvite={() => undefined} />);
    expect(screen.getByRole("button", { name: "Invite" })).toBeInTheDocument();
  });
});

describe("AppHeader Stage menu", () => {
  const stages = {
    active: "review",
    stages: ["edit", "review"],
    onSelect: () => undefined,
  } as const;

  it.each(["editor", "commenter", "viewer"] as const)(
    "keeps Follow and search reachable for a %s link while the right side gives way",
    async (role) => {
      const user = userEvent.setup();
      const onPalette = vi.fn();
      render(
        <AppHeader
          title="Episode"
          guest={{ version: "Shared link", role }}
          stages={role === "viewer" ? undefined : stages}
          onPalette={onPalette}
          menuPeople={<div role="menuitem">Maya · Follow</div>}
          compact
        />,
      );
      expect(
        screen.queryByRole("button", { name: "Commands and shortcuts" }),
      ).toBeNull();
      await user.click(
        screen.getByRole("button", {
          name: role === "viewer" ? "More" : "Stage menu, Review",
        }),
      );
      expect(
        screen.getByRole("menuitem", { name: "Maya · Follow" }),
      ).toBeInTheDocument();
      await user.click(
        screen.getByRole("menuitem", { name: "Commands and shortcuts" }),
      );
      expect(onPalette).toHaveBeenCalledTimes(1);
    },
  );

  it("lists Invite for the host after the stages", async () => {
    const user = userEvent.setup();
    const onInvite = vi.fn();
    render(
      <AppHeader title="Episode" stages={stages} onInvite={onInvite} compact />,
    );
    await user.click(
      screen.getByRole("button", { name: "Stage menu, Review" }),
    );
    await user.click(screen.getByRole("menuitem", { name: "Invite" }));
    expect(onInvite).toHaveBeenCalledTimes(1);
  });

  it("holds only the right side's controls where the Stage bar stays in the header", async () => {
    const user = userEvent.setup();
    render(
      <AppHeader
        title="Episode"
        stages={stages}
        onPalette={() => undefined}
        stagesInMenu={false}
        compact
      />,
    );
    await user.click(screen.getByRole("button", { name: "More" }));
    expect(
      screen.queryByRole("menuitem", { name: /Review/ }),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole("menuitem", { name: "Commands and shortcuts" }),
    ).toBeInTheDocument();
  });

  it("shows the right side, and no More menu, while the header has room", () => {
    render(<AppHeader title="Episode" onPalette={() => undefined} />);
    expect(screen.queryByRole("button", { name: "More" })).toBeNull();
    expect(
      screen.getByRole("button", { name: "Commands and shortcuts" }),
    ).toBeInTheDocument();
  });
});

describe("AppHeader rename", () => {
  async function openRename() {
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: /Episode 14/ }));
    await user.click(
      await screen.findByRole("menuitem", { name: "Rename project" }),
    );
    const field = await screen.findByRole("textbox", { name: "Project name" });
    await waitFor(() => expect(field).toHaveFocus());
    return { user, field };
  }

  it("offers no Rename row without onRename", async () => {
    const user = userEvent.setup();
    setup();
    await user.click(screen.getByRole("button", { name: /Episode 14/ }));
    expect(
      screen.queryByRole("menuitem", { name: "Rename project" }),
    ).toBeNull();
  });

  it("opens a card with the name selected, outside the menu", async () => {
    setup({ onRename: vi.fn() });
    const { field } = await openRename();
    expect(field).toHaveValue("Episode 14");
    expect(field).toHaveFocus();
    expect(field.closest('[role="menu"]')).toBeNull();
    expect(screen.queryByRole("menu")).toBeNull();
  });

  it("applies the trimmed name on Enter and returns focus to the Project button", async () => {
    const onRename = vi.fn();
    setup({ onRename });
    const { user, field } = await openRename();
    await user.clear(field);
    await user.type(field, "  Finale  {Enter}");
    expect(onRename).toHaveBeenCalledExactlyOnceWith("Finale");
    await waitFor(() =>
      expect(screen.getByRole("button", { name: /Episode 14/ })).toHaveFocus(),
    );
    expect(screen.queryByRole("textbox", { name: "Project name" })).toBeNull();
  });

  it("cancels on Escape and does not commit on blur", async () => {
    const onRename = vi.fn();
    setup({ onRename });
    const first = await openRename();
    await first.user.type(first.field, " changed");
    await first.user.tab();
    expect(onRename).not.toHaveBeenCalled();
    await first.user.keyboard("{Escape}");
    expect(screen.queryByRole("textbox", { name: "Project name" })).toBeNull();
    expect(onRename).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: /Episode 14/ })).toHaveFocus();
  });

  it("returns focus to the Project button after a press outside", async () => {
    const onRename = vi.fn();
    setup({ onRename });
    const { user } = await openRename();
    await user.click(document.body);
    await waitFor(() =>
      expect(
        screen.queryByRole("textbox", { name: "Project name" }),
      ).toBeNull(),
    );
    await waitFor(() =>
      expect(screen.getByRole("button", { name: /Episode 14/ })).toHaveFocus(),
    );
    expect(onRename).not.toHaveBeenCalled();
  });

  it("closes on Cancel without renaming and returns focus to the Project button", async () => {
    const onRename = vi.fn();
    setup({ onRename });
    const { user, field } = await openRename();
    await user.type(field, "x");
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("textbox", { name: "Project name" })).toBeNull();
    expect(onRename).not.toHaveBeenCalled();
    await waitFor(() =>
      expect(screen.getByRole("button", { name: /Episode 14/ })).toHaveFocus(),
    );
  });

  it("does not call onRename for an unchanged name", async () => {
    const onRename = vi.fn();
    setup({ onRename });
    const { user } = await openRename();
    await user.keyboard("{Enter}");
    expect(onRename).not.toHaveBeenCalled();
    expect(screen.queryByRole("textbox", { name: "Project name" })).toBeNull();
  });

  it("refuses an empty name inline and keeps the card open", async () => {
    const onRename = vi.fn();
    setup({ onRename });
    const { user, field } = await openRename();
    await user.clear(field);
    await user.keyboard("{Enter}");
    expect(onRename).not.toHaveBeenCalled();
    expect(field).toBeInvalid();
    expect(field).toHaveAccessibleDescription("Enter a project name.");
    await user.type(field, "a");
    expect(field).toBeValid();
  });

  it("shows the reason when the rename is refused and keeps the typing", async () => {
    const onRename = vi.fn().mockRejectedValue(new Error("Nope, too long."));
    setup({ onRename });
    const { user, field } = await openRename();
    await user.type(field, "!{Enter}");
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Nope, too long.",
    );
    expect(field).toHaveValue("Episode 14!");
    expect(field).toHaveAccessibleDescription("Nope, too long.");
    expect(field).toHaveFocus();
  });
});

describe("AppHeader disabled Undo and Redo", () => {
  it("describe why they are off and keep the key hint when they are on", () => {
    setup({
      canUndo: false,
      canRedo: false,
      undoReason: "There is nothing of yours to undo.",
      redoReason: "There is nothing of yours to redo.",
    });
    const undo = screen.getByRole("button", { name: "Undo" });
    const redo = screen.getByRole("button", { name: "Redo" });
    expect(undo).toHaveAttribute("aria-disabled", "true");
    expect(undo).toHaveAccessibleDescription(
      "There is nothing of yours to undo.",
    );
    expectTip(undo, "There is nothing of yours to undo.");
    expectTip(redo, "There is nothing of yours to redo.");
  });

  it("keep the key hint as the title while they are on", () => {
    setup({ canUndo: true, canRedo: true, undoReason: "unused" });
    expect(screen.getByRole("button", { name: "Undo" })).not.toHaveAttribute(
      "data-tip",
      "unused",
    );
    expect(
      screen.getByRole("button", { name: "Undo" }).getAttribute("data-tip"),
    ).toMatch(/^Undo/);
  });
});

describe("AppHeader undo hint", () => {
  const HINT = {
    text: "Two-finger tap to undo",
    shown: true,
    onDismiss: vi.fn(),
  };

  it("undoes once and dismisses when Undo is pressed", async () => {
    const onUndo = vi.fn();
    const onDismiss = vi.fn();
    setup({ onUndo, undoHint: { ...HINT, onDismiss } });
    expect(screen.getByRole("note")).toHaveTextContent(HINT.text);
    await userEvent.click(screen.getByRole("button", { name: "Undo" }));
    expect(onUndo).toHaveBeenCalledOnce();
    expect(onDismiss).toHaveBeenCalledOnce();
  });

  it("dismisses on a press of the note itself, so a tip over the content never traps a tap", async () => {
    const onUndo = vi.fn();
    const onDismiss = vi.fn();
    setup({ onUndo, undoHint: { ...HINT, onDismiss } });
    await userEvent.click(screen.getByRole("note"));
    expect(onDismiss).toHaveBeenCalledOnce();
    expect(onUndo).not.toHaveBeenCalled();
  });

  it("has no accessibility violations while shown", async () => {
    const { container } = setup({ undoHint: HINT });
    await expectNoA11yViolations(container);
  });
});

describe("the guest header's second line, in the styles", () => {
  const css = systemCss().replace(/\s+/g, " ");

  it("lets the role button, the New version pill and the folded line press over 44 px without growing the line", () => {
    const group = css.match(/(\.sys-role-trigger::after,[^{]*)\{([^}]*)\}/);
    expect(group?.[1]).toContain(".sys-role-trigger::after");
    expect(group?.[1]).toContain(".sys-version-pill::after");
    expect(group?.[1]).toContain("button.sys-version-line::after");
    expect(group?.[2]).toContain("position: absolute");
    // Up over the name, which is not pressable, and a hairline down: never under the bar.
    expect(group?.[2]).toContain(
      "inset-block: calc(100% - var(--press-target) + 1px) -1px",
    );
    // The role button grows to both sides, the version buttons toward the line's start.
    expect(css).toMatch(
      /\.sys-role-trigger::after \{ inset-inline: max\( calc\(1px - var\(--space-3\)\), min\(0rem, calc\(\(100% - var\(--press-target\)\) \/ 2\)\) \); \}/,
    );
    expect(css).toMatch(
      /\.sys-version-pill::after,\s*button\.sys-version-line::after \{ inset-inline: min\(0rem, calc\(100% - var\(--press-target\)\)\) 0; \}/,
    );
    expect(css).toMatch(
      /\.sys-header-sub \{ --press-target: var\(--control-height\);/,
    );
    expect(css).toMatch(
      /@container sys-app-header \(max-width: 40rem\) \{ \.sys-header-sub \{ --press-target: var\(--touch-min\); \} \}/,
    );
    expect(css).toMatch(
      /@media \(pointer: coarse\) \{ \.sys-header-sub \{ --press-target: var\(--touch-min\); \} \}/,
    );
  });

  it("keeps the pill and the folded line as tall as the line, whatever the pointer", () => {
    expect(css).toMatch(
      /\.sys-version-pill \{[^}]*block-size: var\(--pill-height\)/,
    );
    expect(css).toMatch(
      /button\.sys-version-line \{[^}]*block-size: var\(--pill-height\)/,
    );
    expect(css).not.toMatch(
      /\.sys-version-pill,\s*button\.sys-version-line \{ min-block-size/,
    );
  });

  it("gives the role button no box of its own beyond its chip", () => {
    const rule = css.match(/\.sys-role-trigger \{([^}]*)\}/)?.[1];
    expect(rule).toContain("padding: 0");
    expect(rule).toContain("font-weight: 500");
    expect(rule).not.toContain("min-block-size");
  });
});

describe("AppHeader as an Editor on a phone", () => {
  const editor = {
    version: "Rough cut",
    role: "editor",
    compact: true,
  } as const;

  it("folds the right side into More, whatever the header's width", async () => {
    const user = userEvent.setup();
    const onPalette = vi.fn();
    render(
      <AppHeader
        title="Episode"
        guest={editor}
        onPalette={onPalette}
        appearance={{ value: "system", onChange: () => undefined }}
        menuPeople={<div role="menuitem">Maya · Follow</div>}
      />,
    );
    expect(
      screen.queryByRole("button", { name: "Commands and shortcuts" }),
    ).toBeNull();
    expect(screen.queryByRole("button", { name: "Appearance" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "More" }));
    expect(
      screen.getByRole("menuitem", { name: "Maya · Follow" }),
    ).toBeInTheDocument();
    await user.click(
      screen.getByRole("menuitem", { name: "Commands and shortcuts" }),
    );
    expect(onPalette).toHaveBeenCalledTimes(1);
  });

  it.each(["viewer", "commenter"] as const)(
    "leaves a %s link's right side on the bar while the header has room",
    (role) => {
      render(
        <AppHeader
          title="Episode"
          guest={{ version: "Rough cut", role, compact: true }}
          onPalette={() => undefined}
        />,
      );
      expect(
        screen.getByRole("button", { name: "Commands and shortcuts" }),
      ).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "More" })).toBeNull();
    },
  );

  it("keeps its right side on the bar off the phone", () => {
    render(
      <AppHeader
        title="Episode"
        guest={{ version: "Rough cut", role: "editor" }}
        onPalette={() => undefined}
      />,
    );
    expect(
      screen.getByRole("button", { name: "Commands and shortcuts" }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "More" })).toBeNull();
  });

  it("lists no Redo row while the header has room", async () => {
    const user = userEvent.setup();
    render(
      <AppHeader title="Episode" guest={editor} onRedo={() => undefined} />,
    );
    await user.click(screen.getByRole("button", { name: "More" }));
    expect(screen.queryByRole("menuitem", { name: "Redo" })).toBeNull();
  });
});

describe("AppHeader at 20 rem and under", () => {
  const editor = {
    version: "Rough cut",
    role: "editor",
    compact: true,
  } as const;

  beforeEach(() => {
    stubResizeObserver();
    const real = window.getComputedStyle.bind(window);
    vi.spyOn(window, "getComputedStyle").mockImplementation((el, pseudo) =>
      el === document.documentElement
        ? ({ ["fontSize"]: "16px" } as CSSStyleDeclaration)
        : real(el, pseudo),
    );
  });
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  function shrink(width: number) {
    const host = document.querySelector(".sys-app-header-host") as HTMLElement;
    act(() =>
      FakeResizeObserver.of(host).fire(host, {
        contentRect: { width } as DOMRectReadOnly,
      }),
    );
  }

  it("moves Redo into the menu, with the reason it is off", async () => {
    const user = userEvent.setup();
    const onRedo = vi.fn();
    render(
      <AppHeader
        title="Episode"
        guest={editor}
        canRedo={false}
        redoReason="Nothing to redo"
        onRedo={onRedo}
      />,
    );
    shrink(320);
    await user.click(screen.getByRole("button", { name: "More" }));
    const row = screen.getByRole("menuitem", { name: /^Redo/ });
    expect(row).toHaveAttribute("aria-disabled", "true");
    expect(row).toHaveTextContent("Nothing to redo");
    await user.click(row);
    expect(onRedo).not.toHaveBeenCalled();
  });

  it("runs Redo from its menu row when there is something to redo", async () => {
    const user = userEvent.setup();
    const onRedo = vi.fn();
    render(<AppHeader title="Episode" guest={editor} onRedo={onRedo} />);
    shrink(320);
    await user.click(screen.getByRole("button", { name: "More" }));
    await user.click(screen.getByRole("menuitem", { name: /^Redo/ }));
    expect(onRedo).toHaveBeenCalledTimes(1);
  });

  it("gives a Viewer no Redo row", async () => {
    const user = userEvent.setup();
    render(
      <AppHeader
        title="Episode"
        guest={{ version: "Rough cut", role: "viewer", compact: true }}
        onPalette={() => undefined}
      />,
    );
    shrink(320);
    await user.click(screen.getByRole("button", { name: "More" }));
    expect(screen.queryByRole("menuitem", { name: /^Redo/ })).toBeNull();
  });
});

describe("AppHeader on a phone host folds its right side in every save state", () => {
  function mockWidth(width: number) {
    const box = (w: number) =>
      ({
        x: 0,
        y: 0,
        left: 0,
        top: 0,
        right: w,
        bottom: 44,
        width: w,
        height: 44,
        toJSON: () => ({}),
      }) as DOMRect;
    vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(
      function rect(this: Element) {
        return this.classList.contains("sys-app-header-host")
          ? box(width)
          : box(0);
      },
    );
  }

  const FAILED = { state: "failed", failure: "unreadable" } as const;

  beforeEach(() => {
    stubResizeObserver();
    mockWidth(360);
    document.documentElement.style.fontSize = "16px";
    document.documentElement.dataset.shell = "phone";
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    document.documentElement.style.fontSize = "";
    delete document.documentElement.dataset.shell;
  });

  it.each([
    ["saved", SAVE],
    ["failed", FAILED],
  ])(
    "renders no Invite or search button for a host while %s, and the Project menu has both",
    async (_name, save) => {
      const user = userEvent.setup();
      const { container } = render(
        <AppHeader
          title="Episode 14"
          save={save}
          onInvite={vi.fn()}
          onPalette={vi.fn()}
          onRename={vi.fn()}
          onMenuCommand={vi.fn()}
        />,
      );
      expect(screen.queryByRole("button", { name: "Invite" })).toBeNull();
      expect(
        screen.queryByRole("button", { name: "Commands and shortcuts" }),
      ).toBeNull();
      expect(container.querySelector(".sys-header-right")).toBeNull();
      expect(container.querySelector(".sys-app-header")).toHaveAttribute(
        "data-right-folded",
      );
      await user.click(screen.getByRole("button", { name: /Episode 14/ }));
      expect(screen.getByRole("menuitem", { name: "Invite" })).toBeVisible();
      expect(
        screen.getByRole("menuitem", { name: "Commands and shortcuts" }),
      ).toBeVisible();
    },
  );

  it("keeps the Following pill in the folded right slot while the Project menu holds the rest", async () => {
    const user = userEvent.setup();
    const { container } = render(
      <AppHeader
        title="Episode 14"
        save={SAVE}
        onInvite={vi.fn()}
        onPalette={vi.fn()}
        onRename={vi.fn()}
        onMenuCommand={vi.fn()}
        peopleSlot={<button type="button">People here</button>}
        followPillSlot={
          <button type="button" aria-label="Stop following Rosa">
            Stop
          </button>
        }
      />,
    );
    expect(container.querySelector(".sys-header-right")).toBeNull();
    expect(screen.queryByRole("button", { name: "People here" })).toBeNull();
    expect(container.querySelector(".sys-header-follow")).toContainElement(
      screen.getByRole("button", { name: "Stop following Rosa" }),
    );
    await user.click(screen.getByRole("button", { name: /Episode 14/ }));
    expect(screen.getByRole("menuitem", { name: "Invite" })).toBeVisible();
  });

  it("leaves the Following pill out of a guest link and off the phone", () => {
    const pill = (
      <button type="button" aria-label="Stop following Rosa">
        Stop
      </button>
    );
    const { unmount } = render(
      <AppHeader
        title="Episode 14"
        save={SAVE}
        guest={{ version: "v3", role: "viewer" }}
        followPillSlot={pill}
      />,
    );
    expect(
      screen.queryByRole("button", { name: "Stop following Rosa" }),
    ).toBeNull();
    unmount();
    delete document.documentElement.dataset.shell;
    render(<AppHeader title="Episode 14" save={SAVE} followPillSlot={pill} />);
    expect(
      screen.queryByRole("button", { name: "Stop following Rosa" }),
    ).toBeNull();
  });

  it("keeps a guest link's search button at the same width", () => {
    render(
      <AppHeader
        title="Episode 14"
        save={SAVE}
        guest={{ version: "v3", role: "viewer" }}
        onPalette={vi.fn()}
      />,
    );
    expect(
      screen.getByRole("button", { name: "Commands and shortcuts" }),
    ).toBeVisible();
  });

  it("keeps Invite and search in the header for a failed save at 600 px", () => {
    mockWidth(600);
    render(
      <AppHeader
        title="Episode 14"
        save={FAILED}
        onInvite={vi.fn()}
        onPalette={vi.fn()}
      />,
    );
    expect(screen.getByRole("button", { name: "Invite" })).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Commands and shortcuts" }),
    ).toBeVisible();
  });

  it("keeps the right side with no phone shell at the same width", () => {
    delete document.documentElement.dataset.shell;
    render(
      <AppHeader
        title="Episode 14"
        save={SAVE}
        onInvite={vi.fn()}
        onPalette={vi.fn()}
      />,
    );
    expect(screen.getByRole("button", { name: "Invite" })).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Commands and shortcuts" }),
    ).toBeVisible();
  });
});

describe("AppHeader at 150% and 200% root text size", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    document.documentElement.style.fontSize = "";
  });

  function mockHostWidth(width: number) {
    const box = (w: number, h: number) =>
      ({
        x: 0,
        y: 0,
        left: 0,
        top: 0,
        right: w,
        bottom: h,
        width: w,
        height: h,
        toJSON: () => ({}),
      }) as DOMRect;
    vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(
      function rect(this: Element) {
        return this.classList.contains("sys-app-header-host")
          ? box(width, 44)
          : box(0, 0);
      },
    );
  }

  it("folds Share and Search into More when root font-size jumps dynamically without a host resize, and restores them at 16px", async () => {
    stubResizeObserver();
    mockHostWidth(390);
    document.documentElement.style.fontSize = "16px";
    const onInvite = vi.fn();
    const onPalette = vi.fn();
    const onMenuCommand = vi.fn();
    const user = userEvent.setup();

    const { container } = render(
      <AppHeader
        title="Episode 14"
        save={SAVE}
        onInvite={onInvite}
        onPalette={onPalette}
        onRename={vi.fn()}
        onMenuCommand={onMenuCommand}
      />,
    );

    expect(screen.getByRole("button", { name: "Invite" })).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Commands and shortcuts" }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "More" })).toBeNull();

    // Bump to 24px (150% text: 390 / 24 = 16.25rem <= 20rem) without firing ResizeObserver.
    act(() => {
      document.documentElement.style.fontSize = "24px";
    });
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "More" })).toBeInTheDocument(),
    );
    expect(screen.queryByRole("button", { name: "Invite" })).toBeNull();
    expect(
      screen.queryByRole("button", { name: "Commands and shortcuts" }),
    ).toBeNull();

    // Bump to 32px (200% text: 390 / 32 = 12.19rem <= 20rem): More and Project remain reachable & accessible.
    act(() => {
      document.documentElement.style.fontSize = "32px";
    });
    const more = screen.getByRole("button", { name: "More" });
    await user.click(more);
    await expectNoA11yViolations(container);
    await user.click(
      screen.getByRole("menuitem", { name: "Commands and shortcuts" }),
    );
    expect(onPalette).toHaveBeenCalledTimes(1);

    await user.click(more);
    await user.click(screen.getByRole("menuitem", { name: "Invite" }));
    expect(onInvite).toHaveBeenCalledTimes(1);

    const project = screen.getByRole("button", { name: /Episode 14/ });
    await user.click(project);
    expect(
      screen.getByRole("menuitem", { name: "Rename project" }),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("menuitem", { name: "All projects" }));
    expect(onMenuCommand).toHaveBeenCalledWith("projects");

    // Restoring 16px restores the right-side controls without requiring a host resize.
    act(() => {
      document.documentElement.style.fontSize = "16px";
    });
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "Invite" }),
      ).toBeInTheDocument(),
    );
    expect(
      screen.getByRole("button", { name: "Commands and shortcuts" }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "More" })).toBeNull();
  });

  it.each([320, 360, 390])(
    "enters overflow immediately at %ipx with 32px root font-size and keeps Share, Search, and Project accessible",
    async (width) => {
      stubResizeObserver();
      mockHostWidth(width);
      document.documentElement.style.fontSize = "32px";
      const onInvite = vi.fn();
      const onPalette = vi.fn();
      const onMenuCommand = vi.fn();
      const user = userEvent.setup();

      const { container } = render(
        <AppHeader
          title="Episode 14"
          save={SAVE}
          onInvite={onInvite}
          onPalette={onPalette}
          onRename={vi.fn()}
          onMenuCommand={onMenuCommand}
        />,
      );

      expect(screen.queryByRole("button", { name: "Invite" })).toBeNull();
      expect(
        screen.queryByRole("button", { name: "Commands and shortcuts" }),
      ).toBeNull();
      const more = screen.getByRole("button", { name: "More" });
      await expectNoA11yViolations(container);

      await user.click(more);
      await user.click(screen.getByRole("menuitem", { name: "Invite" }));
      expect(onInvite).toHaveBeenCalledTimes(1);

      await user.click(more);
      await user.click(
        screen.getByRole("menuitem", { name: "Commands and shortcuts" }),
      );
      expect(onPalette).toHaveBeenCalledTimes(1);

      await user.click(screen.getByRole("button", { name: /Episode 14/ }));
      await user.click(screen.getByRole("menuitem", { name: "All projects" }));
      expect(onMenuCommand).toHaveBeenCalledWith("projects");
    },
  );

  it("falls back to 16px root font-size when computed fontSize is empty in jsdom", () => {
    stubResizeObserver();
    mockHostWidth(320);
    // Unset fontSize -> getComputedStyle returns "" in jsdom -> rootFontPx() falls back to 16px (320 <= 20 * 16).
    document.documentElement.style.fontSize = "";
    render(
      <AppHeader
        title="Episode 14"
        onInvite={() => undefined}
        onPalette={() => undefined}
      />,
    );
    expect(screen.getByRole("button", { name: "More" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Invite" })).toBeNull();
  });
});

describe("the Editor's phone header, in the styles", () => {
  const css = systemCss().replace(/\s+/g, " ");

  it("holds the name at 6.75 rem, so the line wraps instead of crushing it", () => {
    expect(css).toMatch(
      /\.sys-header-guest \{[^}]*min-inline-size: min\(6\.75rem, 40cqi\);/,
    );
    expect(css).not.toMatch(
      /html\[data-frame-short\] \.sys-header-left > \.sys-header-guest/,
    );
    expect(css).toMatch(
      /\.sys-header-left > \.sys-header-guest \{ flex: 1 1 6rem; \}/,
    );
  });

  it("drops the stage's word and Redo from a guest's bar at 20 rem and under", () => {
    const block = css.match(
      /@container sys-app-header \(max-width: 20rem\) \{(?:(?!\} @container).)*?\.sys-header-guest ~ \.sys-header-history \.sys-header-redo[^{]*\{ display: none; \}/,
    );
    expect(block).not.toBeNull();
    expect(css).toMatch(
      /\.sys-header-guest ~ \.sys-header-short \.sys-header-stage-label[^{]*\{ display: none; \}/,
    );
  });

  it("keeps the version control at least a touch target wide", () => {
    for (const selector of [".sys-version-pill", "button.sys-version-line"]) {
      const rule = css.match(
        new RegExp(`(?:^|\\} )${selector.replace(".", "\\.")} \\{([^}]*)\\}`),
      )?.[1];
      expect(rule, selector).toContain("min-inline-size: var(--touch-min)");
    }
  });
});

describe("AppHeader focus after a menu row opens a dialog", () => {
  const stages = {
    active: "review",
    stages: ["edit", "review"],
    onSelect: () => undefined,
  } as const;

  function Harness({ compact }: { compact: boolean }) {
    const [open, setOpen] = useState<null | "Invite" | "Search">(null);
    return (
      <>
        <AppHeader
          title="Episode 14"
          stages={compact ? stages : undefined}
          compact={compact}
          onInvite={() => setOpen("Invite")}
          onPalette={() => setOpen("Search")}
        />
        <Dialog
          open={open !== null}
          onClose={() => setOpen(null)}
          title={open ?? "Closed"}
        >
          <p>Body</p>
        </Dialog>
      </>
    );
  }

  it.each([
    {
      tag: "[GUARD]",
      menu: "the Project menu",
      compact: false,
      trigger: /Episode 14/,
      row: "Invite",
    },
    {
      tag: "[FAILS-OLD]",
      menu: "the Stage menu",
      compact: true,
      trigger: "Stage menu, Review",
      row: "Invite",
    },
    {
      tag: "[FAILS-OLD]",
      menu: "the Stage menu",
      compact: true,
      trigger: "Stage menu, Review",
      row: "Commands and shortcuts",
    },
  ])(
    "$tag $row from $menu: Escape and Close return focus to that menu's button",
    async ({ compact, trigger, row }) => {
      const user = userEvent.setup();
      render(<Harness compact={compact} />);
      const button = screen.getByRole("button", { name: trigger });
      for (const way of ["Escape", "Close"] as const) {
        await user.click(button);
        await user.click(await screen.findByRole("menuitem", { name: row }));
        const dialog = await screen.findByRole("dialog");
        await waitFor(() => expect(screen.queryByRole("menu")).toBeNull());
        if (way === "Escape") await user.keyboard("{Escape}");
        else
          await user.click(
            within(dialog).getByRole("button", { name: "Close" }),
          );
        await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
        await waitFor(() => expect(button).toHaveFocus());
      }
    },
  );
});

setProjectAnnotations(preview);
const composed = composeStories(storyModule);

async function runStory(Story: {
  run: (options: { canvasElement: HTMLElement }) => Promise<void>;
}) {
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  await Story.run({ canvasElement });
  return canvasElement;
}

describe("AppHeader stories", () => {
  it("lets a host's people control take the place of the list", async () => {
    const canvas = within(await runStory(composed.PeopleSlot));
    expect(
      canvas.getByRole("button", { name: "People here, 3" }),
    ).toBeVisible();
    expect(canvas.queryByRole("list", { name: "People here" })).toBeNull();
  });

  it("opens the history from Undo's context menu", async () => {
    const { UndoHistory } = composed;
    const canvas = within(await runStory(UndoHistory));
    fireEvent.contextMenu(canvas.getByRole("button", { name: "Undo" }));
    expect(UndoHistory.args.onHistory).toHaveBeenCalledOnce();
  });

  it("gives a commenter no Invite and no Undo", async () => {
    const canvas = within(await runStory(composed.Guest));
    expect(canvas.queryByRole("button", { name: "Invite" })).toBeNull();
    expect(canvas.queryByRole("button", { name: "Undo" })).toBeNull();
  });

  it.each([
    ["GuestFollowing", "Follows the latest version"],
    ["GuestFrozen", "Pinned to this version"],
  ] as const)("%s says %s", async (name, label) => {
    const canvas = within(await runStory(composed[name]));
    expect(canvas.getByRole("img", { name: label })).toBeVisible();
    expect(canvas.queryByRole("button", { name: /New version/ })).toBeNull();
  });

  it("folds a phone editor's search into More and keeps Undo and Redo", async () => {
    const canvas = within(await runStory(composed.GuestEditorPhone));
    expect(canvas.getByRole("button", { name: "More" })).toBeVisible();
    expect(
      canvas.queryByRole("button", { name: "Commands and shortcuts" }),
    ).toBeNull();
    expect(canvas.getByRole("button", { name: "Undo" })).toBeVisible();
    expect(canvas.getByRole("button", { name: "Redo" })).toBeVisible();
  });

  it("keeps the Stage menu and Undo on a narrow editor's bar", async () => {
    const canvas = within(await runStory(composed.GuestEditorNarrow));
    expect(canvas.getByRole("button", { name: /^Stage menu, / })).toBeVisible();
    expect(canvas.getByRole("button", { name: "Undo" })).toBeVisible();
  });

  it("keeps Undo focusable but off while loading, with no save status", async () => {
    const canvas = within(await runStory(composed.Loading));
    expect(canvas.getByRole("button", { name: /Episode 14/ })).toBeVisible();
    const undo = canvas.getByRole("button", { name: "Undo" });
    expect(undo).toHaveAttribute("aria-disabled", "true");
    undo.focus();
    expect(undo).toHaveFocus();
    expect(canvas.queryByRole("status")).toBeNull();
  });

  it("counts what waits while offline", async () => {
    const canvas = within(await runStory(composed.Offline));
    expect(canvas.getByRole("status")).toHaveTextContent("2 waiting");
  });

  it("says a save failed, with no Retry beside it", async () => {
    const canvas = within(await runStory(composed.Failed));
    expect(canvas.getByRole("status")).toHaveTextContent("Save failed");
    expect(canvas.getByRole("button", { name: "Save failed" })).toBeVisible();
    expect(canvas.queryByRole("button", { name: /Retry/ })).toBeNull();
  });

  it("keeps every stage tab and the name on a tablet", async () => {
    const canvas = within(await runStory(composed.TabletLabels));
    for (const label of ["Record", "Prepare", "Edit", "Review", "Deliver"]) {
      expect(
        canvas.getByRole("tab", { name: new RegExp(`^${label}\\b`) }),
      ).toBeInTheDocument();
    }
    expect(canvas.getAllByText("Episode Eleven").length).toBeGreaterThan(0);
  });

  it("keeps the failed Save light on a tablet", async () => {
    const canvas = within(await runStory(composed.TabletSaveFailed));
    expect(canvas.getByRole("button", { name: "Save failed" })).toBeVisible();
  });
});
