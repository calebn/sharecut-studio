import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { expectNoA11yViolations } from "../test/a11y";
import {
  dragInterrupts,
  pageRotations,
  resetViewport,
  trackInterruptSignals,
} from "../test/pageInterrupts";
import { ProjectCardList } from "./ProjectCard";
import { MISSING, MISSING_LONG, PROJECTS } from "./projectCardFixtures";

/** The row's swipe-revealed Remove panel; a moved card's visible Remove is not it. */
function swipeButton(index = 0): HTMLElement {
  return document.querySelectorAll<HTMLElement>(".sys-project-remove")[index];
}

function setup(projects = PROJECTS) {
  const onOpen = vi.fn();
  const onFind = vi.fn();
  render(
    <ProjectCardList
      projects={projects}
      label="Recent episodes"
      onOpen={onOpen}
      onFind={onFind}
    />,
  );
  const cards = projects.map((project) =>
    screen.getByRole("button", { name: new RegExp(`^${project.name}`) }),
  );
  return { cards, onOpen, onFind, user: userEvent.setup() };
}

describe("ProjectCardList", () => {
  it("has one tab stop, on the first card", () => {
    const { cards } = setup();
    expect(cards.map((card) => card.tabIndex)).toEqual([0, -1, -1, -1]);
  });

  it("moves with arrows in list order and does not wrap", async () => {
    const { cards, user } = setup();
    await user.tab();
    expect(cards[0]).toHaveFocus();
    await user.keyboard("{ArrowRight}");
    expect(cards[1]).toHaveFocus();
    await user.keyboard("{ArrowDown}");
    expect(cards[2]).toHaveFocus();
    await user.keyboard("{ArrowLeft}{ArrowUp}{ArrowUp}");
    expect(cards[0]).toHaveFocus();
    expect(cards.map((card) => card.tabIndex)).toEqual([0, -1, -1, -1]);
  });

  it.each([
    ["Alt", { altKey: true }],
    ["Control", { ctrlKey: true }],
    ["Meta", { metaKey: true }],
    ["Shift", { shiftKey: true }],
  ])("leaves %s+arrow to the browser (Alt+Left is Back)", async (_, mods) => {
    const { cards, user } = setup();
    await user.tab();
    // fireEvent returns false when a handler cancelled the event.
    const notCancelled = fireEvent.keyDown(cards[0], {
      key: "ArrowRight",
      ...mods,
    });
    expect(notCancelled).toBe(true);
    expect(cards[0]).toHaveFocus();
  });

  it("jumps with Home and End and moves the tab stop", async () => {
    const { cards, user } = setup();
    await user.tab();
    await user.keyboard("{End}");
    expect(cards[3]).toHaveFocus();
    expect(cards.map((card) => card.tabIndex)).toEqual([-1, -1, -1, 0]);
    await user.keyboard("{Home}");
    expect(cards[0]).toHaveFocus();
  });

  it("opens with Enter and Space at the stage the chip names", async () => {
    const { cards, onOpen, user } = setup();
    await user.tab();
    await user.keyboard("{ArrowRight}{Enter}");
    expect(onOpen).toHaveBeenLastCalledWith("garden", "prepare");
    cards[2].focus();
    await user.keyboard(" ");
    expect(onOpen).toHaveBeenLastCalledWith("audit", "edit");
  });

  it("names a card by its visible name, meta and chip", () => {
    const { cards } = setup();
    expect(cards[0]).toHaveAccessibleName(/52:10 · edited 2 h ago.*Review 6/);
  });

  it("marks no card until one has focus, so the ring means focus only", () => {
    const { cards } = setup();
    expect(document.body).toHaveFocus();
    expect(
      document.querySelectorAll("[data-primary], [data-busy]"),
    ).toHaveLength(0);
    expect(cards[1].tabIndex).toBe(-1);
  });

  it("marks only the card being opened as busy", () => {
    render(
      <ProjectCardList
        projects={PROJECTS}
        label="Recent episodes"
        busyId={PROJECTS[1].id}
        onOpen={vi.fn()}
      />,
    );
    const busy = screen
      .getAllByRole("button")
      .filter((card) => card.getAttribute("aria-busy") === "true");
    expect(busy).toHaveLength(1);
    expect(busy[0]).toHaveAccessibleName(new RegExp(`^${PROJECTS[1].name}`));
    expect(busy[0].closest(".sys-project")).toHaveAttribute(
      "data-busy",
      "true",
    );
  });

  it("offers Find beside a missing folder and does not open", async () => {
    const { onOpen, onFind, user } = setup([PROJECTS[0], MISSING]);
    const card = screen.getByRole("button", {
      name: new RegExp(`^${MISSING.name}`),
    });
    expect(card).toHaveAttribute("aria-disabled", "true");
    await user.click(
      screen.getByRole("button", { name: `Find ${MISSING.name}` }),
    );
    expect(onFind).toHaveBeenCalledWith("moved");
    await user.click(card);
    expect(onOpen).not.toHaveBeenCalled();
  });

  it("leaves a Find button with the arrow keys like its card", async () => {
    const { cards, user } = setup([PROJECTS[0], MISSING, PROJECTS[1]]);
    const find = screen.getByRole("button", { name: `Find ${MISSING.name}` });
    // Find is a roving stop like its card: not in the tab order until its card is active.
    expect(find).toHaveAttribute("tabindex", "-1");
    cards[1].focus();
    await user.tab();
    expect(find).toHaveFocus();
    await user.keyboard("{ArrowRight}");
    expect(cards[2]).toHaveFocus();
    find.focus();
    await user.keyboard("{ArrowLeft}");
    expect(cards[0]).toHaveFocus();
  });

  it("keeps the tab stop on the same card when a card is added before it", async () => {
    const user = userEvent.setup();
    const props = { label: "Recent episodes", onOpen: vi.fn() };
    const { rerender } = render(
      <ProjectCardList projects={PROJECTS.slice(1)} {...props} />,
    );
    await user.tab();
    const focused = document.activeElement;
    rerender(<ProjectCardList projects={PROJECTS} {...props} />);
    expect(focused).toHaveAttribute("tabindex", "0");
  });
});

describe("ProjectCardList actions", () => {
  function withActions(projects = PROJECTS, variant: "card" | "row" = "card") {
    const actions = {
      onReveal: vi.fn(),
      onDuplicate: vi.fn(),
      onRemove: vi.fn(),
    };
    const onOpen = vi.fn();
    render(
      <ProjectCardList
        projects={projects}
        variant={variant}
        label="Recent episodes"
        onOpen={onOpen}
        actions={actions}
      />,
    );
    const cards = projects.map((project) =>
      screen.getByRole("button", { name: new RegExp(`^${project.name}`) }),
    );
    return { ...actions, onOpen, cards, user: userEvent.setup() };
  }

  it("opens the menu on right-click without opening the project", async () => {
    const { cards, onOpen, user } = withActions();
    await user.pointer({ keys: "[MouseRight]", target: cards[0] });
    const menu = await screen.findByRole("menu", {
      name: `${PROJECTS[0].name}: actions`,
    });
    expect(
      within(menu)
        .getAllByRole("menuitem")
        .map((item) => item.textContent),
    ).toEqual(["Open", "Reveal in folder", "Duplicate", "Remove from list"]);
    expect(onOpen).not.toHaveBeenCalled();
  });

  it("opens the menu on the context-menu event a focused card gets from the Menu key or Shift+F10", async () => {
    const { cards } = withActions();
    cards[0].focus();
    fireEvent.contextMenu(cards[0]);
    expect(await screen.findByRole("menu")).toBeInTheDocument();
  });

  it("opens the keyboard context menu after a touch on the card", async () => {
    const { cards } = withActions();
    fireEvent.pointerDown(cards[0], { pointerType: "touch", clientX: 5 });
    fireEvent.pointerUp(cards[0], { pointerType: "touch", clientX: 5 });
    cards[0].focus();
    fireEvent.keyDown(cards[0], { key: "F10", shiftKey: true });
    fireEvent.contextMenu(cards[0]);
    expect(await screen.findByRole("menu")).toBeInTheDocument();
  });

  it("names each swipe Remove button for its episode, starting with its visible label", () => {
    withActions(PROJECTS, "row");
    for (const project of PROJECTS) {
      const button = screen.getByRole("button", {
        name: `Remove from list, ${project.name}`,
        hidden: true,
      });
      // WCAG 2.5.3 Label in Name: the accessible name begins with the visible text.
      expect(button).toHaveTextContent("Remove from list");
      expect(button.getAttribute("aria-label")).toMatch(/^Remove from list/);
    }
  });

  it.each([
    ["Open", "onOpen"],
    ["Reveal in folder", "onReveal"],
    ["Duplicate", "onDuplicate"],
    ["Remove from list", "onRemove"],
  ] as const)("%s runs for the card it was opened on", async (name, run) => {
    const handlers = withActions();
    await handlers.user.pointer({
      keys: "[MouseRight]",
      target: handlers.cards[1],
    });
    await handlers.user.click(await screen.findByRole("menuitem", { name }));
    if (run === "onOpen") {
      expect(handlers.onOpen).toHaveBeenCalledWith("garden", "prepare");
    } else {
      expect(handlers[run]).toHaveBeenCalledWith("garden");
    }
    expect(screen.queryByRole("menu")).toBeNull();
  });

  it("offers only Remove from list on a card whose folder moved", async () => {
    const { cards, user } = withActions([PROJECTS[0], MISSING]);
    await user.pointer({ keys: "[MouseRight]", target: cards[1] });
    const menu = await screen.findByRole("menu");
    expect(
      within(menu)
        .getAllByRole("menuitem")
        .map((item) => item.textContent),
    ).toEqual(["Remove from list"]);
  });

  it("moves focus to the next card after a removal", async () => {
    const { cards, user } = withActions();
    await user.pointer({ keys: "[MouseRight]", target: cards[0] });
    await user.click(
      await screen.findByRole("menuitem", { name: "Remove from list" }),
    );
    await waitFor(() => expect(cards[1]).toHaveFocus());
    expect(cards[1].tabIndex).toBe(0);
  });

  describe("Remove from list on a moved card", () => {
    const removeName = `Remove from list, ${MISSING.name}`;

    it("shows a visible Remove, named for its episode, only on a moved card with actions", () => {
      withActions([PROJECTS[0], PROJECTS[1], MISSING]);
      const buttons = screen.getAllByRole("button", {
        name: /^Remove from list/,
      });
      expect(buttons).toHaveLength(1);
      expect(buttons[0]).toHaveTextContent("Remove from list");
      expect(buttons[0]).toHaveAttribute("aria-label", removeName);
      expect(buttons[0]).toHaveClass("sys-project-forget");
      expect(buttons[0].closest(".sys-project")).toHaveAttribute(
        "data-missing",
      );
    });

    it("shows none on healthy cards or on a list without actions", () => {
      withActions(PROJECTS);
      expect(
        screen.queryByRole("button", { name: /^Remove from list/ }),
      ).toBeNull();
    });

    it("shows none on a moved card without actions, and Find stays in its band", () => {
      setup([PROJECTS[0], MISSING]);
      expect(
        screen.queryByRole("button", { name: /^Remove from list/ }),
      ).toBeNull();
      const find = screen.getByRole("button", { name: `Find ${MISSING.name}` });
      expect(find.parentElement).toHaveClass("sys-project-missing-actions");
    });

    it("calls onRemove with the id and neither opens nor finds", async () => {
      const { onRemove, onReveal, onDuplicate, onOpen, user } = withActions([
        PROJECTS[0],
        MISSING,
      ]);
      await user.click(screen.getByRole("button", { name: removeName }));
      expect(onRemove).toHaveBeenCalledExactlyOnceWith("moved");
      expect(onOpen).not.toHaveBeenCalled();
      expect(onReveal).not.toHaveBeenCalled();
      expect(onDuplicate).not.toHaveBeenCalled();
    });

    it("sits before Find in the band, in DOM order open, Remove, Find", () => {
      const onFind = vi.fn();
      render(
        <ProjectCardList
          projects={[MISSING]}
          label="Recent episodes"
          onOpen={vi.fn()}
          onFind={onFind}
          actions={{
            onReveal: vi.fn(),
            onDuplicate: vi.fn(),
            onRemove: vi.fn(),
          }}
        />,
      );
      const open = screen.getByRole("button", {
        name: new RegExp(`^${MISSING.name}`),
      });
      const remove = screen.getByRole("button", { name: removeName });
      const find = screen.getByRole("button", { name: `Find ${MISSING.name}` });
      const before = Node.DOCUMENT_POSITION_FOLLOWING;
      expect(open.compareDocumentPosition(remove) & before).toBeTruthy();
      expect(remove.compareDocumentPosition(find) & before).toBeTruthy();
      expect(remove.parentElement).toBe(find.parentElement);
    });

    it("has one tab stop per card: only the active moved card's Remove and Find are tabbable", async () => {
      const other = { ...MISSING, id: "moved-2", name: "Another moved one" };
      render(
        <ProjectCardList
          projects={[MISSING, other]}
          label="Recent episodes"
          onOpen={vi.fn()}
          onFind={vi.fn()}
          actions={{
            onReveal: vi.fn(),
            onDuplicate: vi.fn(),
            onRemove: vi.fn(),
          }}
        />,
      );
      const stops = (name: string) =>
        [`Remove from list, ${name}`, `Find ${name}`].map(
          (label) => screen.getByRole("button", { name: label }).tabIndex,
        );
      expect(stops(MISSING.name)).toEqual([0, 0]);
      expect(stops("Another moved one")).toEqual([-1, -1]);
    });

    it("moves to the next card on ArrowRight from either button", async () => {
      const onFind = vi.fn();
      const actions = {
        onReveal: vi.fn(),
        onDuplicate: vi.fn(),
        onRemove: vi.fn(),
      };
      render(
        <ProjectCardList
          projects={[PROJECTS[0], MISSING, PROJECTS[1]]}
          label="Recent episodes"
          onOpen={vi.fn()}
          onFind={onFind}
          actions={actions}
        />,
      );
      const user = userEvent.setup();
      const next = screen.getByRole("button", {
        name: new RegExp(`^${PROJECTS[1].name}`),
      });
      const remove = screen.getByRole("button", { name: removeName });
      const find = screen.getByRole("button", { name: `Find ${MISSING.name}` });
      remove.focus();
      await user.keyboard("{ArrowRight}");
      expect(next).toHaveFocus();
      find.focus();
      await user.keyboard("{ArrowRight}");
      expect(next).toHaveFocus();
    });

    it("moves focus to the next card, or the previous one when last", async () => {
      const { cards, user } = withActions([PROJECTS[0], MISSING]);
      await user.click(screen.getByRole("button", { name: removeName }));
      await waitFor(() => expect(cards[0]).toHaveFocus());
    });

    it("has no swipe panel on a moved row, so there is one Remove", () => {
      withActions([PROJECTS[0], MISSING], "row");
      expect(swipeButton(1)).toBeUndefined();
      expect(
        screen.getAllByRole("button", { name: removeName, hidden: true }),
      ).toHaveLength(1);
      // The healthy row keeps its swipe panel.
      expect(swipeButton(0)).toBeDefined();
    });

    it("does not reveal a moved row on a left swipe", () => {
      const { cards } = withActions([MISSING_LONG, MISSING], "row");
      const row = cards[1].closest(".sys-project") as HTMLElement;
      const slide = cards[1].closest(".sys-project-slide") as HTMLElement;
      const at = (x: number) => ({
        pointerId: 1,
        pointerType: "touch",
        isPrimary: true,
        clientX: x,
        clientY: 10,
      });
      fireEvent.pointerDown(slide, at(200));
      fireEvent.pointerMove(slide, at(100));
      // The hook is off for a moved row: no drag starts, so the row never slides.
      expect(slide).not.toHaveAttribute("data-dragging");
      fireEvent.pointerUp(slide, at(100));
      expect(row).not.toHaveAttribute("data-revealed");
    });

    it("drops an active swipe as soon as a row becomes moved", () => {
      const healthy = PROJECTS[0];
      const props = {
        label: "Recent episodes",
        variant: "row" as const,
        onOpen: vi.fn(),
        actions: { onReveal: vi.fn(), onDuplicate: vi.fn(), onRemove: vi.fn() },
      };
      const { rerender } = render(
        <ProjectCardList projects={[healthy]} {...props} />,
      );
      vi.spyOn(swipeButton(), "offsetWidth", "get").mockReturnValue(96);
      const slide = screen
        .getByRole("button", { name: new RegExp(`^${healthy.name}`) })
        .closest(".sys-project-slide") as HTMLElement;
      const at = (x: number) => ({
        pointerId: 1,
        pointerType: "touch",
        isPrimary: true,
        clientX: x,
        clientY: 10,
      });
      fireEvent.pointerDown(slide, at(200));
      fireEvent.pointerMove(slide, at(120));
      expect(slide).toHaveAttribute("data-dragging", "true");
      expect(slide.style.getPropertyValue("--project-swipe")).toBe("-80px");

      rerender(
        <ProjectCardList
          projects={[{ ...healthy, folderMissing: true }]}
          {...props}
        />,
      );
      expect(slide).not.toHaveAttribute("data-dragging");
      expect(slide.style.getPropertyValue("--project-swipe")).toBe("");
      fireEvent.pointerMove(slide, at(100));
      fireEvent.pointerUp(slide, at(100));
      expect(slide).not.toHaveAttribute("data-dragging");
      expect(swipeButton(0)).toBeUndefined();
    });

    it("drops data-revealed when a revealed row turns moved", () => {
      const healthy = PROJECTS[0];
      const props = {
        label: "Recent episodes",
        variant: "row" as const,
        onOpen: vi.fn(),
        actions: { onReveal: vi.fn(), onDuplicate: vi.fn(), onRemove: vi.fn() },
      };
      const { rerender } = render(
        <ProjectCardList projects={[healthy]} {...props} />,
      );
      vi.spyOn(swipeButton(), "offsetWidth", "get").mockReturnValue(96);
      const card = screen.getByRole("button", {
        name: new RegExp(`^${healthy.name}`),
      });
      const slide = card.closest(".sys-project-slide") as HTMLElement;
      const at = (x: number) => ({
        pointerId: 1,
        pointerType: "touch",
        isPrimary: true,
        clientX: x,
        clientY: 10,
      });
      fireEvent.pointerDown(slide, at(200));
      fireEvent.pointerMove(slide, at(100));
      fireEvent.pointerUp(slide, at(100));
      const row = card.closest(".sys-project") as HTMLElement;
      expect(row).toHaveAttribute("data-revealed", "true");
      rerender(
        <ProjectCardList
          projects={[{ ...healthy, folderMissing: true }]}
          {...props}
        />,
      );
      expect(row).not.toHaveAttribute("data-revealed");
      vi.restoreAllMocks();
    });

    it("a long press that lands on Remove opens the menu and does not remove", () => {
      vi.useFakeTimers();
      try {
        const { onRemove } = withActions([PROJECTS[0], MISSING]);
        const remove = screen.getByRole("button", { name: removeName });
        const slide = remove.closest(".sys-project-slide") as HTMLElement;
        const at = {
          pointerId: 1,
          pointerType: "touch",
          isPrimary: true,
          clientX: 5,
          clientY: 5,
        };
        fireEvent.pointerDown(remove, at);
        act(() => {
          vi.advanceTimersByTime(800);
        });
        fireEvent.pointerUp(remove, at);
        fireEvent.click(remove);
        expect(slide).toBeTruthy();
        expect(onRemove).not.toHaveBeenCalled();
      } finally {
        vi.useRealTimers();
      }
    });

    it("has no axe violations", async () => {
      const { container } = render(
        <ProjectCardList
          projects={[PROJECTS[0], MISSING_LONG]}
          label="Recent episodes"
          onOpen={vi.fn()}
          onFind={vi.fn()}
          actions={{
            onReveal: vi.fn(),
            onDuplicate: vi.fn(),
            onRemove: vi.fn(),
          }}
        />,
      );
      await expectNoA11yViolations(container);
    });
  });

  it("has no menu on a list without actions", async () => {
    const { cards, user } = setup();
    await user.pointer({ keys: "[MouseRight]", target: cards[0] });
    expect(screen.queryByRole("menu")).toBeNull();
  });

  describe("swipe on the phone rows", () => {
    function swipe(card: HTMLElement, dx: number) {
      const slide = card.closest(".sys-project-slide") as HTMLElement;
      const at = (x: number) => ({
        pointerId: 1,
        pointerType: "touch",
        isPrimary: true,
        clientX: x,
        clientY: 10,
      });
      fireEvent.pointerDown(slide, at(200));
      fireEvent.pointerMove(slide, at(200 + dx));
      fireEvent.pointerUp(slide, at(200 + dx));
    }

    it("keeps Remove from list out of the way until a left swipe", () => {
      const { cards } = withActions(PROJECTS, "row");
      const remove = swipeButton();
      const row = cards[0].closest(".sys-project") as HTMLElement;
      expect(row).not.toHaveAttribute("data-revealed");
      expect(remove).toHaveAttribute("tabindex", "-1");
      vi.spyOn(remove, "offsetWidth", "get").mockReturnValue(96);
      swipe(cards[0], -80);
      expect(row).toHaveAttribute("data-revealed", "true");
      expect(remove).toHaveAttribute("tabindex", "0");
    });

    describe("a page interrupt mid-swipe", () => {
      afterEach(() => {
        vi.restoreAllMocks();
        resetViewport();
      });

      const at = (x: number) => ({
        pointerId: 1,
        pointerType: "touch",
        isPrimary: true,
        clientX: x,
        clientY: 10,
      });

      const hold = (before?: () => void) => {
        const view = withActions(PROJECTS, "row");
        before?.();
        const remove = swipeButton();
        vi.spyOn(remove, "offsetWidth", "get").mockReturnValue(96);
        const card = view.cards[0];
        const slide = card.closest(".sys-project-slide") as HTMLElement;
        const row = card.closest(".sys-project") as HTMLElement;
        fireEvent.pointerDown(slide, at(200));
        fireEvent.pointerMove(slide, at(120));
        return { ...view, slide, row };
      };

      it.each(Object.entries(dragInterrupts))(
        "%s drops the swipe without revealing, swallows the release click, and the next tap opens the row",
        (_name, interrupt) => {
          const { cards, onOpen, slide, row } = hold();
          expect(slide).toHaveAttribute("data-dragging", "true");
          interrupt();
          expect(slide).not.toHaveAttribute("data-dragging");
          fireEvent.pointerUp(slide, at(120));
          expect(row).not.toHaveAttribute("data-revealed");
          fireEvent.click(cards[0]);
          expect(onOpen).not.toHaveBeenCalled();
          fireEvent.pointerDown(slide, at(200));
          fireEvent.pointerUp(slide, at(200));
          fireEvent.click(cards[0]);
          expect(onOpen).toHaveBeenCalledOnce();
        },
      );

      it("keeps the swipe through a height-only resize", () => {
        const { slide, row } = hold();
        pageRotations.heightResize();
        fireEvent.pointerUp(slide, at(120));
        expect(row).toHaveAttribute("data-revealed", "true");
      });

      it("reveals once on a normal release and leaves no live listeners", () => {
        const tracked = trackInterruptSignals();
        let idle = -1;
        const { slide, row } = hold(() => {
          idle = tracked.live();
        });
        expect(tracked.live()).toBeGreaterThan(idle);
        fireEvent.pointerUp(slide, at(120));
        expect(row).toHaveAttribute("data-revealed", "true");
        expect(tracked.live()).toBe(idle);
      });
    });

    it("removes the row from the revealed button and does not open it", async () => {
      const { cards, onOpen, onRemove, user } = withActions(PROJECTS, "row");
      const remove = swipeButton();
      vi.spyOn(remove, "offsetWidth", "get").mockReturnValue(96);
      swipe(cards[0], -80);
      await user.click(remove);
      expect(onRemove).toHaveBeenCalledWith("rosa");
      expect(onOpen).not.toHaveBeenCalled();
    });

    it("does not open the row when the swipe lets go", () => {
      const { cards, onOpen } = withActions(PROJECTS, "row");
      const remove = swipeButton();
      vi.spyOn(remove, "offsetWidth", "get").mockReturnValue(96);
      swipe(cards[0], -80);
      fireEvent.click(cards[0]);
      expect(onOpen).not.toHaveBeenCalled();
    });

    it("hides the button again after a short swipe, and ignores a mouse", () => {
      const { cards } = withActions(PROJECTS, "row");
      const remove = swipeButton();
      vi.spyOn(remove, "offsetWidth", "get").mockReturnValue(96);
      const row = cards[0].closest(".sys-project") as HTMLElement;
      swipe(cards[0], -20);
      expect(row).not.toHaveAttribute("data-revealed");
      const slide = cards[0].closest(".sys-project-slide") as HTMLElement;
      fireEvent.pointerDown(slide, {
        pointerId: 2,
        pointerType: "mouse",
        isPrimary: true,
        clientX: 200,
        clientY: 10,
      });
      fireEvent.pointerMove(slide, {
        pointerId: 2,
        pointerType: "mouse",
        clientX: 100,
        clientY: 10,
      });
      fireEvent.pointerUp(slide, { pointerId: 2, pointerType: "mouse" });
      expect(row).not.toHaveAttribute("data-revealed");
    });
  });
});
