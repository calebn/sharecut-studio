import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import {
  cleanup,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ComponentType } from "react";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import preview from "../../../.storybook/preview";
import { StartTile } from "../../system/StartTile";
import { first } from "../../test/at";
import { UNAVAILABLE_REASON } from "../../utils/disabledReason";
import { HomeView, type HomeViewProps } from "./HomeView";
import * as stories from "./HomeView.stories";
import { RECENTS } from "./homeFixture";
import { OpenOther } from "./OpenOther";

function phoneView(
  phase: HomeViewProps["phase"],
  projects: HomeViewProps["projects"],
  extra: Partial<HomeViewProps> = {},
) {
  return (
    <HomeView
      phase={phase}
      projects={projects}
      setup={null}
      showInstallHint={false}
      dropActive={false}
      onOpenProject={vi.fn()}
      onFindProject={vi.fn()}
      onRevealProject={vi.fn()}
      onDuplicateProject={vi.fn()}
      onRemoveProject={vi.fn()}
      onImport={vi.fn()}
      onRecord={vi.fn()}
      onOpenOther={vi.fn()}
      onGetReady={vi.fn()}
      onChooseModels={vi.fn()}
      onCancelSetup={vi.fn()}
      onRetrySetup={vi.fn()}
      onDismissSetup={vi.fn()}
      onReopenSetup={vi.fn()}
      onDismissHint={vi.fn()}
      onSettings={vi.fn()}
      onConnectAgent={vi.fn()}
      onHelp={vi.fn()}
      {...extra}
    />
  );
}

function setupPhone(
  phase: HomeViewProps["phase"],
  projects: HomeViewProps["projects"],
) {
  return render(phoneView(phase, projects));
}

function setup(props: Partial<HomeViewProps> = {}) {
  const handlers = {
    onOpenProject: vi.fn(),
    onFindProject: vi.fn(),
    onRevealProject: vi.fn(),
    onDuplicateProject: vi.fn(),
    onRemoveProject: vi.fn(),
    onImport: vi.fn(),
    onRecord: vi.fn(),
    onOpenOther: vi.fn(),
    onGetReady: vi.fn(),
    onChooseModels: vi.fn(),
    onCancelSetup: vi.fn(),
    onRetrySetup: vi.fn(),
    onDismissSetup: vi.fn(),
    onReopenSetup: vi.fn(),
    onDismissHint: vi.fn(),
    onSettings: vi.fn(),
    onConnectAgent: vi.fn(),
    onHelp: vi.fn(),
  };
  render(
    <HomeView
      phase="ready"
      projects={RECENTS}
      setup={null}
      showInstallHint={false}
      dropActive={false}
      {...handlers}
      {...props}
    />,
  );
  return { ...handlers, user: userEvent.setup() };
}

/** A caller that keeps the dismissed flag the way Home's screen does. */
function Flow({
  initial,
  waiting,
}: {
  initial: "card" | "line";
  waiting: number;
}) {
  const [dismissed, setDismissed] = useState(initial === "line");
  return (
    <HomeView
      phase="ready"
      projects={RECENTS}
      setup={dismissed ? null : { state: "needed", sizeLabel: "about 2 GB" }}
      setupLine={dismissed && waiting > 0 ? { count: waiting } : null}
      showInstallHint={false}
      dropActive={false}
      onOpenProject={vi.fn()}
      onRevealProject={vi.fn()}
      onDuplicateProject={vi.fn()}
      onRemoveProject={vi.fn()}
      onImport={vi.fn()}
      onRecord={vi.fn()}
      onOpenOther={vi.fn()}
      onGetReady={vi.fn()}
      onChooseModels={vi.fn()}
      onCancelSetup={vi.fn()}
      onRetrySetup={vi.fn()}
      onDismissSetup={() => setDismissed(true)}
      onReopenSetup={() => setDismissed(false)}
      onDismissHint={vi.fn()}
      onSettings={vi.fn()}
      onConnectAgent={vi.fn()}
      onHelp={vi.fn()}
    />
  );
}

/** The drop line; the removal line is a separate status node. */
function dropStatus(): HTMLElement {
  return first(screen.getAllByRole("status"));
}

describe("HomeView", () => {
  it("opens the focused primary card at its stage with Enter", async () => {
    const { user, onOpenProject } = setup();
    await user.tab();
    await user.tab();
    await user.tab();
    const first = screen.getByRole("button", {
      name: /^Rosa and Maya, week 42/,
    });
    first.focus();
    await user.keyboard("{Enter}");
    expect(onOpenProject).toHaveBeenCalledWith("rosa", "review");
  });

  it("keeps focus where the person put it when the list arrives", () => {
    const field = document.createElement("input");
    document.body.append(field);
    field.focus();
    setup({ autoFocusPrimary: true });
    expect(field).toHaveFocus();
    field.remove();
  });

  it("skips a folder-missing card when it takes focus on load", () => {
    setup({
      autoFocusPrimary: true,
      projects: [
        { ...first(RECENTS), id: "gone", name: "Gone", folderMissing: true },
        ...RECENTS.slice(1),
      ],
    });
    expect(screen.getByRole("button", { name: /^Gone/ })).not.toHaveFocus();
    expect(document.activeElement?.hasAttribute("data-project-open")).toBe(
      true,
    );
    expect(document.activeElement).not.toHaveAttribute("aria-disabled");
  });

  it("calls onRemoveProject from a moved card's visible Remove from list", async () => {
    const moved = {
      ...first(RECENTS),
      id: "gone",
      name: "Gone",
      folderMissing: true,
    };
    const { user, onRemoveProject, onOpenProject } = setup({
      projects: [moved, ...RECENTS.slice(1)],
    });
    await user.click(
      screen.getByRole("button", { name: "Remove from list, Gone" }),
    );
    expect(onRemoveProject).toHaveBeenCalledExactlyOnceWith("gone");
    expect(onOpenProject).not.toHaveBeenCalled();
  });

  it("reveals the Import tile after the person removes the last Recent card", async () => {
    const user = userEvent.setup();
    const moved = { ...first(RECENTS), folderMissing: true };
    const onRemoveProject = vi.fn();
    const view = render(
      phoneView("ready", [moved], { autoFocusPrimary: true, onRemoveProject }),
    );
    await user.click(screen.getByRole("button", { name: /^Remove from list/ }));
    expect(onRemoveProject).toHaveBeenCalledExactlyOnceWith(moved.id);
    const rect = vi
      .spyOn(HTMLElement.prototype, "getBoundingClientRect")
      .mockImplementation(function (this: HTMLElement) {
        return this.matches(".sys-start--import")
          ? new DOMRect(0, -202, 256, 144)
          : new DOMRect();
      });
    const scroll = vi.spyOn(window, "scrollBy").mockImplementation(() => {});
    try {
      view.rerender(phoneView("empty", [], { autoFocusPrimary: true }));
      expect(
        screen.getByRole("button", { name: /^Import audio/ }),
      ).toHaveFocus();
      expect(scroll).toHaveBeenCalledOnce();
    } finally {
      rect.mockRestore();
      scroll.mockRestore();
    }
  });

  it("leaves the person's new focus alone when the last removal finishes", async () => {
    const user = userEvent.setup();
    const moved = { ...first(RECENTS), folderMissing: true };
    const view = render(
      phoneView("ready", [moved], { autoFocusPrimary: true }),
    );
    await user.click(screen.getByRole("button", { name: /^Remove from list/ }));
    const menu = screen.getByRole("button", { name: "ShareCut app menu" });
    menu.focus();
    view.rerender(phoneView("empty", [], { autoFocusPrimary: true }));
    expect(menu).toHaveFocus();
  });

  it("speaks the removal in its own polite status, a new node for each announcement", () => {
    const view = render(
      phoneView("ready", RECENTS, {
        removedAnnouncement: { text: "Removed from list: Gone.", seq: 1 },
      }),
    );
    const line = screen.getByText("Removed from list: Gone.");
    const status = line.closest("[role=status]")!;
    expect(status).toHaveClass("sr-only");
    expect(status.closest("ul")).toBeNull();
    view.rerender(
      phoneView("ready", RECENTS, {
        removedAnnouncement: { text: "Removed from list: Gone.", seq: 2 },
      }),
    );
    // The live region stays; only the text node inside it is new, so it is spoken again.
    expect(
      screen.getByText("Removed from list: Gone.").closest("[role=status]"),
    ).toBe(status);
    expect(screen.getByText("Removed from list: Gone.")).not.toBe(line);
    view.rerender(phoneView("ready", RECENTS));
    expect(screen.queryByText(/^Removed from list:/)).toBeNull();
  });

  it("says a failed read in words and tries again", async () => {
    const onRetryLoad = vi.fn();
    const { user } = setup({ phase: "error", projects: [], onRetryLoad });
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Couldn't load your episodes.",
    );
    expect(
      screen.getByRole("button", { name: /^Import audio/ }),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(onRetryLoad).toHaveBeenCalledOnce();
  });

  it("focuses the first card on load only when asked", () => {
    setup({ autoFocusPrimary: true });
    expect(
      screen.getByRole("button", { name: /^Rosa and Maya, week 42/ }),
    ).toHaveFocus();
  });

  it("focuses the Import tile on load when there are no episodes", () => {
    setup({ autoFocusPrimary: true, phase: "empty", projects: [] });
    expect(screen.getByRole("button", { name: /^Import audio/ })).toHaveFocus();
  });

  it("takes focus on load without scrolling the tiles away", () => {
    const focus = vi.spyOn(HTMLElement.prototype, "focus");
    setup({ autoFocusPrimary: true });
    expect(focus).toHaveBeenCalledWith({ preventScroll: true });
    focus.mockRestore();
  });

  it("starts an episode from the Import and Record tiles", async () => {
    const { user, onImport, onRecord } = setup();
    await user.click(screen.getByRole("button", { name: /^Import audio/ }));
    await user.click(screen.getByRole("button", { name: /^Record/ }));
    expect(onImport).toHaveBeenCalledOnce();
    expect(onRecord).toHaveBeenCalledOnce();
  });

  it("dismisses the Setup card from its more menu", async () => {
    const { user, onDismissSetup } = setup({
      setup: { state: "needed", sizeLabel: "about 2 GB" },
    });
    await user.click(screen.getByRole("button", { name: "More about setup" }));
    await user.click(screen.getByRole("menuitem", { name: "Not now" }));
    expect(onDismissSetup).toHaveBeenCalledOnce();
  });

  it("shows the waiting line with its count and reopens the card", async () => {
    const { user, onReopenSetup } = setup({ setupLine: { count: 1 } });
    expect(screen.getByText("1 episode is waiting for setup.")).toBeTruthy();
    const button = screen.getByRole("button", { name: "Show setup" });
    expect(button.getAttribute("aria-describedby")).toBe(
      screen.getByText("1 episode is waiting for setup.").id,
    );
    await user.click(button);
    expect(onReopenSetup).toHaveBeenCalledOnce();
  });

  it("counts several waiting episodes and shows no line without a prop", () => {
    const { unmount } = render(<Flow initial="line" waiting={3} />);
    expect(screen.getByText("3 episodes are waiting for setup.")).toBeTruthy();
    unmount();
    setup();
    expect(screen.queryByRole("button", { name: "Show setup" })).toBeNull();
  });

  it("moves focus to the line after Not now and to Get ready after Show setup", async () => {
    const user = userEvent.setup();
    render(<Flow initial="card" waiting={2} />);
    await user.click(screen.getByRole("button", { name: "More about setup" }));
    await user.click(screen.getByRole("menuitem", { name: "Not now" }));
    const line = await screen.findByRole("button", { name: "Show setup" });
    await waitFor(() => expect(document.activeElement).toBe(line));
    await user.keyboard("{Enter}");
    const getReady = await screen.findByRole("button", { name: "Get ready" });
    await waitFor(() => expect(document.activeElement).toBe(getReady));
    await user.click(screen.getByRole("button", { name: "More about setup" }));
    await user.click(screen.getByRole("menuitem", { name: "Not now" }));
    const again = await screen.findByRole("button", { name: "Show setup" });
    await waitFor(() => expect(document.activeElement).toBe(again));
  });

  it("falls to the first episode when Not now leaves no line", async () => {
    const user = userEvent.setup();
    render(<Flow initial="card" waiting={0} />);
    await user.click(screen.getByRole("button", { name: "More about setup" }));
    await user.click(screen.getByRole("menuitem", { name: "Not now" }));
    await waitFor(() =>
      expect(document.activeElement?.hasAttribute("data-project-open")).toBe(
        true,
      ),
    );
  });

  it("moves focus off a line that unmounts while it holds focus", async () => {
    const { rerender } = render(<Flow initial="line" waiting={1} />);
    const line = screen.getByRole("button", { name: "Show setup" });
    line.focus();
    rerender(<Flow initial="line" waiting={0} />);
    expect(screen.queryByRole("button", { name: "Show setup" })).toBeNull();
    await waitFor(() =>
      expect(document.activeElement?.hasAttribute("data-project-open")).toBe(
        true,
      ),
    );
  });

  it("folds Help and More into the wordmark's app menu", async () => {
    const { user, onSettings, onConnectAgent, onHelp } = setup();
    expect(screen.queryByRole("button", { name: /^Help/ })).toBeNull();
    expect(screen.queryByRole("button", { name: "More" })).toBeNull();
    const trigger = screen.getByRole("button", { name: "ShareCut app menu" });
    expect(trigger).toHaveAttribute("data-app-menu");
    for (const [name, handler] of [
      ["Settings", onSettings],
      ["Connect agent", onConnectAgent],
      ["Help", onHelp],
    ] as const) {
      await user.click(trigger);
      await user.click(screen.getByRole("menuitem", { name }));
      expect(handler).toHaveBeenCalledOnce();
      expect(screen.queryByRole("menu")).toBeNull();
    }
  });

  it("dismisses the install hint", async () => {
    const { user, onDismissHint } = setup({ showInstallHint: true });
    const hint = screen.getByRole("heading", {
      name: "For full screen, tap Share, then Add to Home Screen.",
    });
    expect(hint.querySelector("svg")).toHaveAttribute("aria-hidden", "true");
    await user.click(
      screen.getByRole("button", { name: "Dismiss: Add to Home Screen hint" }),
    );
    expect(onDismissHint).toHaveBeenCalledOnce();
  });

  it("announces the drop in a polite live region", () => {
    setup({ dropActive: true });
    expect(dropStatus()).toHaveTextContent("Drop to start an episode");
  });

  it("shows the working line beside the Recent heading and marks the card opening", () => {
    setup({ working: "Opening…", busyId: first(RECENTS).id });
    const head = screen.getByRole("heading", { name: "Recent" }).parentElement;
    expect(head).toContainElement(screen.getByText("Opening…"));
    expect(screen.getByText("Opening…")).toHaveRole("status");
    const busy = screen
      .getAllByRole("button")
      .filter((card) => card.getAttribute("aria-busy") === "true");
    expect(busy).toHaveLength(1);
    expect(first(busy)).toHaveAccessibleName(
      new RegExp(`^${first(RECENTS).name}`),
    );
  });

  it("styles the audio tools guide link as a sys- text button", () => {
    setup({ setup: { state: "tools-missing", sizeLabel: "" } });
    expect(
      screen.getByRole("link", { name: "Setup guide for the audio tools" }),
    ).toHaveClass("sys-text-btn");
  });

  it("stays quiet when nothing is dragged", () => {
    setup();
    expect(dropStatus()).toBeEmptyDOMElement();
  });
});

describe("HomeView empty, loading and drop", () => {
  it("makes Import audio the filled primary tile only when empty", () => {
    setup({ phase: "empty", projects: [] });
    expect(screen.getByRole("button", { name: /^Import audio/ })).toHaveClass(
      "sys-start--primary",
    );
    expect(screen.getByRole("button", { name: /^Record/ })).not.toHaveClass(
      "sys-start--primary",
    );
  });

  it("keeps Import audio the only filled action while Setup needs models", () => {
    setup({
      phase: "empty",
      projects: [],
      setup: { state: "needed", sizeLabel: "about 2 GB" },
    });
    expect(screen.getByRole("button", { name: /^Import audio/ })).toHaveClass(
      "sys-start--primary",
    );
    expect(screen.getByRole("button", { name: /^Import audio/ })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Get ready" })).not.toHaveClass(
      "primary",
    );
    expect(
      document.querySelectorAll(".primary, .sys-start--primary"),
    ).toHaveLength(1);
  });

  it("puts the tiles at the top and names the drop on a narrow empty Home", () => {
    const rect = vi
      .spyOn(HTMLElement.prototype, "getBoundingClientRect")
      .mockReturnValue({ width: 390 } as DOMRect);
    try {
      setup({ phase: "empty", projects: [] });
      const tiles = document.querySelector(".sys-home-main .sys-home-tiles");
      expect(tiles).toContainElement(
        screen.getByRole("button", { name: /^Import audio/ }),
      );
      expect(tiles).toContainElement(
        screen.getByRole("button", { name: /^Record/ }),
      );
      expect(document.querySelector(".sys-home-bar")).toBeNull();
      expect(screen.getByText("Drop a file anywhere to start.")).toBeVisible();
    } finally {
      rect.mockRestore();
    }
  });

  it("keeps the phone bar and no drop line once there are recents", () => {
    const rect = vi
      .spyOn(HTMLElement.prototype, "getBoundingClientRect")
      .mockReturnValue({ width: 390 } as DOMRect);
    try {
      setup();
      expect(document.querySelector(".sys-home-bar")).not.toBeNull();
      expect(screen.queryByText(/Drop a file anywhere/)).toBeNull();
    } finally {
      rect.mockRestore();
    }
  });

  it("keeps DOM order equal to visual order in both phone phases", () => {
    const rect = vi
      .spyOn(HTMLElement.prototype, "getBoundingClientRect")
      .mockReturnValue({ width: 390 } as DOMRect);
    try {
      const empty = setupPhone("empty", []);
      const main = document.querySelector("main")!;
      const tiles = document.querySelector(".sys-home-tiles")!;
      expect(main.contains(tiles)).toBe(true);
      expect(
        tiles.compareDocumentPosition(
          screen.getByRole("heading", { name: "Recent" }),
        ) & Node.DOCUMENT_POSITION_FOLLOWING,
      ).toBeTruthy();
      empty.unmount();
      setupPhone("ready", RECENTS);
      const bar = document.querySelector(".sys-home-bar")!;
      expect(document.querySelector("main")!.contains(bar)).toBe(false);
      expect(
        screen
          .getByRole("heading", { name: "Recent" })
          .compareDocumentPosition(bar) & Node.DOCUMENT_POSITION_FOLLOWING,
      ).toBeTruthy();
    } finally {
      rect.mockRestore();
    }
  });

  it("shows no phone tiles while loading, then first places them for the result", () => {
    const rect = vi
      .spyOn(HTMLElement.prototype, "getBoundingClientRect")
      .mockReturnValue({ width: 390 } as DOMRect);
    try {
      const loading = setupPhone("loading", []);
      expect(
        screen.queryByRole("button", { name: /^Import audio/ }),
      ).toBeNull();
      expect(document.querySelector(".sys-home-bar")).toBeNull();
      loading.rerender(phoneView("empty", []));
      expect(
        document.querySelector("main .sys-home-tiles .sys-start--import"),
      ).not.toBeNull();
      expect(document.querySelector(".sys-home-bar")).toBeNull();
      loading.unmount();
      const again = setupPhone("loading", []);
      again.rerender(phoneView("ready", RECENTS));
      expect(
        document.querySelector(".sys-home-bar .sys-start--import"),
      ).not.toBeNull();
      expect(document.querySelector("main .sys-home-tiles")).toBeNull();
    } finally {
      rect.mockRestore();
    }
  });

  it("shows the bar once a phone load turns slow, and not before", () => {
    const rect = vi
      .spyOn(HTMLElement.prototype, "getBoundingClientRect")
      .mockReturnValue({ width: 390 } as DOMRect);
    try {
      const fast = render(
        <>{phoneView("loading", [], { loadingElapsedMs: 1000 })}</>,
      );
      expect(document.querySelector(".sys-home-bar")).toBeNull();
      fast.unmount();
      render(<>{phoneView("loading", [], { loadingElapsedMs: 5000 })}</>);
      expect(
        document.querySelector(".sys-home-bar .sys-start--import"),
      ).not.toBeNull();
      expect(
        document.querySelector(".sys-home-bar .sys-start--record"),
      ).not.toBeNull();
    } finally {
      rect.mockRestore();
    }
  });

  describe("holding a wide Home's first load", () => {
    const tiles = () => document.querySelector(".sys-home-tiles");
    const head = () => document.querySelector(".sys-home-recent-head");
    const setupHold = () => document.querySelector(".sys-home-hold--setup");

    it("keeps the tile row and the Recent head mounted, held, before the first answer", () => {
      setup({ phase: "loading", projects: [], loadingElapsedMs: 1000 });
      expect(tiles()).toHaveAttribute("data-held");
      expect(tiles()).toHaveAttribute("inert");
      expect(tiles()?.querySelector(".sys-start--160")).not.toBeNull();
      expect(tiles()?.querySelector(".sys-start--primary")).toBeNull();
      expect(head()).toHaveAttribute("data-held");
      expect(head()).not.toHaveAttribute("inert");
      expect(document.querySelector("#home-recent")).toHaveTextContent(
        "Recent",
      );
      expect(
        document
          .querySelector(".sys-home-recent")
          ?.getAttribute("aria-labelledby"),
      ).toBe("home-recent");
    });

    it("draws the skeleton inside Home with the row counts of the answer's layout", () => {
      setup({ phase: "loading", projects: [], loadingElapsedMs: 1000 });
      const blocks = document.querySelector(
        ".sys-home .sys-skeleton-blocks--cards",
      );
      expect(blocks?.querySelectorAll(".sys-skeleton-block")).toHaveLength(6);
      expect(
        document.querySelector(".sys-home-recent .sys-skeleton"),
      ).not.toBeNull();
    });

    it("shows the tiles and head at the slow load, as the desktop twin of the phone bar", async () => {
      setup({ phase: "loading", projects: [], loadingElapsedMs: 5000 });
      await waitFor(() => expect(tiles()).not.toHaveAttribute("data-held"));
      expect(tiles()).not.toHaveAttribute("inert");
      expect(head()).not.toHaveAttribute("data-held");
      expect(tiles()?.querySelector(".sys-start--160")).not.toBeNull();
      expect(tiles()?.querySelector(".sys-start--primary")).toBeNull();
    });

    it("releases the hold with the answer: 220 primary when empty, 160 default when ready", () => {
      const first = render(
        phoneView("loading", [], { loadingElapsedMs: 1000 }),
      );
      expect(tiles()).toHaveAttribute("data-held");
      first.rerender(phoneView("empty", []));
      expect(tiles()).not.toHaveAttribute("data-held");
      expect(tiles()).not.toHaveAttribute("inert");
      expect(tiles()?.querySelector(".sys-start--220")).not.toBeNull();
      expect(tiles()?.querySelector(".sys-start--primary")).not.toBeNull();
      first.unmount();
      const second = render(
        phoneView("loading", [], { loadingElapsedMs: 1000 }),
      );
      second.rerender(phoneView("ready", RECENTS));
      expect(tiles()).not.toHaveAttribute("data-held");
      expect(tiles()?.querySelector(".sys-start--160")).not.toBeNull();
      expect(head()).not.toHaveAttribute("data-held");
    });

    it("keeps the same tile row element through the hold and the answer", () => {
      const view = render(phoneView("loading", [], { loadingElapsedMs: 1000 }));
      const before = tiles();
      view.rerender(phoneView("ready", RECENTS));
      expect(tiles()).toBe(before);
    });

    it("never holds again once it has answered or failed, so Try again keeps the tiles", () => {
      const view = render(phoneView("error", []));
      expect(tiles()).not.toHaveAttribute("data-held");
      view.rerender(phoneView("loading", [], { loadingElapsedMs: 1000 }));
      expect(tiles()).not.toHaveAttribute("data-held");
      expect(tiles()).not.toHaveAttribute("inert");
      expect(head()).not.toHaveAttribute("data-held");
      view.rerender(phoneView("ready", RECENTS));
      view.rerender(phoneView("loading", [], { loadingElapsedMs: 1000 }));
      expect(tiles()).not.toHaveAttribute("data-held");
    });

    it("holds the Setup card body that is checking or needed, but not its status or an actionable state", () => {
      const view = render(
        phoneView("loading", [], {
          loadingElapsedMs: 1000,
          setup: { state: "needed", sizeLabel: "about 2 GB" },
        }),
      );
      expect(setupHold()).toHaveAttribute("data-held");
      expect(setupHold()).not.toHaveAttribute("inert");
      expect(
        setupHold()?.querySelector(".sys-setup > .sr-only"),
      ).not.toBeNull();
      view.rerender(
        phoneView("loading", [], {
          loadingElapsedMs: 1000,
          setup: { state: "checking", sizeLabel: "about 2 GB" },
        }),
      );
      expect(setupHold()).toHaveAttribute("data-held");
      for (const state of [
        "downloading",
        "failed",
        "check-error",
        "tools-missing",
        "tools-unsupported",
      ] as const) {
        view.rerender(
          phoneView("loading", [], {
            loadingElapsedMs: 1000,
            setup: { state, sizeLabel: "about 2 GB" },
          }),
        );
        expect(setupHold()).not.toHaveAttribute("data-held");
      }
    });

    it("keeps the Setup card in one element when the hold ends", () => {
      const props = {
        loadingElapsedMs: 1000,
        setup: { state: "needed", sizeLabel: "about 2 GB" },
      } satisfies Partial<HomeViewProps>;
      const view = render(phoneView("loading", [], props));
      const card = document.querySelector(".sys-setup");
      view.rerender(phoneView("ready", RECENTS, props));
      expect(document.querySelector(".sys-setup")).toBe(card);
      expect(setupHold()).not.toHaveAttribute("data-held");
    });

    it("holds the install hint inertly until the answer or the slow load", () => {
      const view = render(
        phoneView("loading", [], {
          loadingElapsedMs: 1000,
          showInstallHint: true,
        }),
      );
      const hold = () =>
        document.querySelector(".sys-home-hold:not(.sys-home-hold--setup)");
      expect(hold()).toHaveAttribute("data-held");
      expect(hold()).toHaveAttribute("inert");
      view.rerender(phoneView("ready", RECENTS, { showInstallHint: true }));
      expect(hold()).not.toHaveAttribute("data-held");
      expect(hold()).not.toHaveAttribute("inert");
    });

    it("keeps the working status outside the hold so an import started while loading is announced", () => {
      setup({
        phase: "loading",
        projects: [],
        loadingElapsedMs: 1000,
        working: "Importing 2 files",
      });
      const status = screen.getByText("Importing 2 files");
      expect(status).toHaveAttribute("role", "status");
      expect(status.parentElement).toBe(head());
      expect(status.closest("[inert]")).toBeNull();
    });

    it("shows the drop overlay while the tiles are held", () => {
      setup({
        phase: "loading",
        projects: [],
        loadingElapsedMs: 1000,
        dropActive: true,
      });
      expect(
        screen.getAllByText("Drop to start an episode").length,
      ).toBeGreaterThan(0);
    });

    it("does not hold a phone's loading skeleton rows", () => {
      const rect = vi
        .spyOn(HTMLElement.prototype, "getBoundingClientRect")
        .mockReturnValue({ width: 390 } as DOMRect);
      try {
        render(
          phoneView("loading", [], {
            loadingElapsedMs: 1000,
            setup: { state: "needed", sizeLabel: "about 2 GB" },
          }),
        );
        expect(document.querySelector("[data-held]")).toBeNull();
        expect(
          document.querySelectorAll(
            ".sys-home .sys-skeleton-blocks--list .sys-skeleton-block",
          ),
        ).toHaveLength(4);
      } finally {
        rect.mockRestore();
      }
    });
  });

  it("leaves the drop line to the Import tile on a wide empty Home", () => {
    setup({ phase: "empty", projects: [] });
    expect(screen.queryByText(/Drop a file anywhere/)).toBeNull();
  });

  it("keeps Import audio default when there are recents", () => {
    setup();
    expect(
      screen.getByRole("button", { name: /^Import audio/ }),
    ).not.toHaveClass("sys-start--primary");
  });

  it("has one h1, the ShareCut wordmark", () => {
    setup();
    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(
      "ShareCut",
    );
  });

  it("calls onRetryLoad from the slow skeleton", async () => {
    const onRetryLoad = vi.fn();
    const { user } = setup({
      phase: "loading",
      projects: [],
      loadingElapsedMs: 5000,
      onRetryLoad,
    });
    await user.click(screen.getByRole("button", { name: "Retry" }));
    expect(onRetryLoad).toHaveBeenCalledOnce();
  });

  it("words the drop with the dragged file count", () => {
    setup({ dropActive: true, dropCount: 3 });
    expect(screen.getByText("Drop to add 3 files")).toBeInTheDocument();
  });

  it("words the drop without a count", () => {
    setup({ dropActive: true });
    expect(screen.getByText("Drop to add files")).toBeInTheDocument();
  });
});

describe("HomeView start tiles", () => {
  it("shows the key caps of the keys Home binds, on the filled tile too", () => {
    for (const props of [{}, { phase: "empty" as const, projects: [] }]) {
      setup(props);
      const caps = (name: RegExp) =>
        screen.getByRole("button", { name }).querySelector(".sys-keys");
      expect(caps(/^Import audio/)).toHaveTextContent(/I$/);
      expect(caps(/^Record/)).toHaveTextContent(/^R$/);
      cleanup();
    }
  });
});

describe("OpenOther", () => {
  it("submits the path with Enter", async () => {
    const onSubmit = vi.fn();
    const user = userEvent.setup();
    render(
      <OpenOther
        mode="path"
        path="/ep"
        defaultOpen
        onChooseFolder={vi.fn()}
        onPathChange={vi.fn()}
        onSubmit={onSubmit}
      />,
    );
    await user.click(
      screen.getByRole("textbox", { name: "Folder of the episode" }),
    );
    await user.keyboard("{Enter}");
    expect(onSubmit).toHaveBeenCalledOnce();
  });

  const renderOpen = () => {
    render(
      <OpenOther
        mode="path"
        path="/ep"
        defaultOpen
        onChooseFolder={vi.fn()}
        onPathChange={vi.fn()}
        onSubmit={vi.fn()}
      />,
    );
    return userEvent.setup();
  };

  it("asks the phone keyboard to leave the path alone and shows an example", () => {
    renderOpen();
    const field = screen.getByRole("textbox", {
      name: "Folder of the episode",
    });
    expect(field).toHaveAttribute("autocapitalize", "off");
    expect(field).toHaveAttribute("autocorrect", "off");
    expect(field).toHaveAttribute("spellcheck", "false");
    expect(field).toHaveAttribute("placeholder", "~/ShareCut/My episode");
  });

  it("closes on Esc from the field and focuses the trigger", async () => {
    const user = renderOpen();
    await user.click(
      screen.getByRole("textbox", { name: "Folder of the episode" }),
    );
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("form")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Open other…" })).toHaveFocus();
  });

  it("closes on Esc from the Open button and focuses the trigger", async () => {
    const user = renderOpen();
    screen.getByRole("button", { name: "Open" }).focus();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Open other…" })).toHaveFocus();
  });
});

describe("OpenOther mode flip", () => {
  const props = {
    path: "",
    onChooseFolder: vi.fn(),
    onPathChange: vi.fn(),
    onSubmit: vi.fn(),
  };

  it("keeps the trigger mounted, opens the field and focuses it", () => {
    const { rerender } = render(<OpenOther mode="picker" {...props} />);
    const trigger = screen.getByRole("button", { name: "Open other…" });
    trigger.focus();
    rerender(<OpenOther mode="path" {...props} />);
    expect(screen.getByRole("button", { name: "Open other…" })).toBe(trigger);
    expect(
      screen.getByRole("textbox", { name: "Folder of the episode" }),
    ).toHaveFocus();
  });
});

describe("HomeView library slot", () => {
  it("draws the library after Recent, as a table on a wide Home", () => {
    const library = vi.fn((layout: "table" | "list") => (
      <section aria-label="Library slot" data-layout={layout} />
    ));
    setup({ library });
    const recent = screen.getByRole("heading", { name: "Recent" });
    const slot = screen.getByRole("region", { name: "Library slot" });
    expect(
      recent.compareDocumentPosition(slot) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    expect(library).toHaveBeenLastCalledWith("table");
  });

  it("asks for the list layout on a narrow Home", () => {
    const rect = vi
      .spyOn(HTMLElement.prototype, "getBoundingClientRect")
      .mockReturnValue({ width: 390 } as DOMRect);
    try {
      const library = vi.fn(() => null);
      setup({ library });
      expect(library).toHaveBeenLastCalledWith("list");
    } finally {
      rect.mockRestore();
    }
  });

  it("draws nothing without a library", () => {
    setup();
    expect(screen.queryByRole("region", { name: "Library slot" })).toBeNull();
  });

  it("renders a native Cancel button beside working status when onCancelWorking is provided", async () => {
    const onCancelWorking = vi.fn();
    const { user } = setup({
      working: "Importing 2 files · 45%",
      onCancelWorking,
    });
    expect(screen.getByText("Importing 2 files · 45%")).toBeVisible();
    const cancel = screen.getByRole("button", { name: "Cancel" });
    await user.click(cancel);
    expect(onCancelWorking).toHaveBeenCalledOnce();
  });
});

describe("StartTile size 80", () => {
  it("renders a disabled reason as part of the tile name", () => {
    render(
      <StartTile
        kind="record"
        size={80}
        state="disabled"
        disabledReason="Finish the current save first."
        onActivate={vi.fn()}
      />,
    );
    expect(
      screen.getByRole("button", { name: /^Record/ }),
    ).toHaveAccessibleName(/Finish the current save first\./);
    expect(screen.getByText("Finish the current save first.")).toBeVisible();
  });

  it.each(["", "   "])(
    "shows UNAVAILABLE_REASON and blocks activation for blank disabledReason %j",
    async (blank) => {
      const onActivate = vi.fn();
      render(
        <StartTile
          kind="record"
          size={80}
          state="disabled"
          disabledReason={blank}
          onActivate={onActivate}
        />,
      );
      const button = screen.getByRole("button", { name: /^Record/ });
      expect(button).toHaveAttribute("aria-disabled", "true");
      expect(screen.getByText(UNAVAILABLE_REASON)).toBeVisible();
      await userEvent.click(button);
      expect(onActivate).not.toHaveBeenCalled();
    },
  );
});

setProjectAnnotations(preview);

const {
  SetupDismissedWaiting,
  EmptySetupNeeded,
  WithRecents,
  Opening,
  CardMenu,
  AppMenu,
  FolderMoved,
  PhoneFolderMoved,
  Loading,
  LoadingSlow,
  LoadFailed,
  WithSegmentLibrary,
} = composeStories({
  ...stories,
  AppMenu: { ...stories.AppMenu, play: undefined },
  CardMenu: { ...stories.CardMenu, play: undefined },
  LoadingSlow: { ...stories.LoadingSlow, play: undefined },
});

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

describe("HomeView stories", () => {
  it("reports the episodes waiting for setup and reopens it", async () => {
    const canvasElement = await runStory(SetupDismissedWaiting);
    const canvas = within(canvasElement);
    expect(canvas.getByText("2 episodes are waiting for setup.")).toBeVisible();
    await userEvent.click(canvas.getByRole("button", { name: "Show setup" }));
    expect(SetupDismissedWaiting.args.onReopenSetup).toHaveBeenCalledOnce();
  });

  it("keeps Import audio primary while setup is needed", async () => {
    const canvasElement = await runStory(EmptySetupNeeded);
    const canvas = within(canvasElement);
    expect(canvas.getByRole("button", { name: /^Import audio/ })).toHaveClass(
      "sys-start--primary",
    );
    expect(canvas.getByRole("button", { name: "Get ready" })).not.toHaveClass(
      "primary",
    );
  });

  it("opens a recent episode at its stage", async () => {
    const canvasElement = await runStory(WithRecents);
    const canvas = within(canvasElement);
    await userEvent.click(
      canvas.getByRole("button", { name: /^Rosa and Maya, week 42/ }),
    );
    expect(WithRecents.args.onOpenProject).toHaveBeenCalledWith(
      "rosa",
      "review",
    );
  });

  it("marks the episode being opened as busy", async () => {
    const canvasElement = await runStory(Opening);
    const canvas = within(canvasElement);
    expect(canvas.getByText("Opening…")).toBeVisible();
    expect(
      canvas.getByRole("button", { name: /^Rosa and Maya, week 42/ }),
    ).toHaveAttribute("aria-busy", "true");
  });

  it("offers the card menu on right click and removes from the list", async () => {
    await runStory(CardMenu);
    await userEvent.pointer({
      keys: "[MouseRight]",
      target: screen.getByRole("button", { name: /^Rosa and Maya, week 42/ }),
    });
    expect(
      await within(document.body).findByRole("menuitem", { name: "Open" }),
    ).toBeVisible();
    for (const name of ["Reveal in folder", "Duplicate", "Remove from list"]) {
      expect(
        within(document.body).getByRole("menuitem", { name }),
      ).toBeVisible();
    }
    await userEvent.click(
      within(document.body).getByRole("menuitem", { name: "Remove from list" }),
    );
    expect(CardMenu.args.onRemoveProject).toHaveBeenCalledWith(
      CardMenu.args.projects?.[0]?.id,
    );
  });

  it("lists the app menu rows", async () => {
    const canvasElement = await runStory(AppMenu);
    const canvas = within(canvasElement);
    await userEvent.click(
      canvas.getByRole("button", { name: "ShareCut app menu" }),
    );
    const menu = within(canvas.getByRole("menu", { name: "App menu" }));
    expect(menu.getAllByRole("menuitem").map((row) => row.textContent)).toEqual(
      ["Settings", "Connect agent", "Help"],
    );
    await userEvent.click(menu.getByRole("menuitem", { name: "Help" }));
    expect(AppMenu.args.onHelp).toHaveBeenCalledOnce();
  });

  it("removes a moved episode without opening it", async () => {
    const canvasElement = await runStory(FolderMoved);
    const canvas = within(canvasElement);
    await userEvent.click(
      canvas.getByRole("button", { name: /^Remove from list, Listener/ }),
    );
    expect(FolderMoved.args.onRemoveProject).toHaveBeenCalledWith("audit");
    expect(FolderMoved.args.onOpenProject).not.toHaveBeenCalled();
  });

  it("removes a moved episode on a phone", async () => {
    const canvasElement = await runStory(PhoneFolderMoved);
    const canvas = within(canvasElement);
    await userEvent.click(
      canvas.getByRole("button", { name: /^Remove from list, Listener/ }),
    );
    expect(PhoneFolderMoved.args.onRemoveProject).toHaveBeenCalledWith("audit");
  });

  it("keeps the import tile inert while loading", async () => {
    const canvasElement = await runStory(Loading);
    const importTile = canvasElement.querySelector(".sys-start--import");
    expect(importTile).not.toBeNull();
    expect(importTile?.closest("[inert]")).not.toBeNull();
  });

  it("offers Retry when loading is slow", async () => {
    const canvasElement = await runStory(LoadingSlow);
    const canvas = within(canvasElement);
    expect(
      await canvas.findByRole("button", { name: /^Import audio/ }),
    ).toBeVisible();
    await userEvent.click(canvas.getByRole("button", { name: "Retry" }));
    expect(LoadingSlow.args.onRetryLoad).toHaveBeenCalledOnce();
  });

  it("retries a failed load", async () => {
    const canvasElement = await runStory(LoadFailed);
    const canvas = within(canvasElement);
    await userEvent.click(canvas.getByRole("button", { name: "Try again" }));
    expect(LoadFailed.args.onRetryLoad).toHaveBeenCalledOnce();
  });

  it("shows the segment library with its rows", async () => {
    const canvasElement = await runStory(WithSegmentLibrary);
    const canvas = within(canvasElement);
    expect(
      canvas.getByRole("heading", { name: "Segment library" }),
    ).toBeVisible();
    expect(
      canvas.getByRole("button", { name: "Play Cold open" }),
    ).toBeVisible();
  });
});
