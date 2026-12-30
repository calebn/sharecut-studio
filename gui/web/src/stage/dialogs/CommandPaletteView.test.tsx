import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ComponentType } from "react";
import { describe, expect, it, vi } from "vitest";
import preview from "../../../.storybook/preview";
import { openDialogViaLauncher } from "../../storybook/openDialog";
import { expectNoA11yViolations } from "../../test/a11y";
import { at, first } from "../../test/at";
import { waitForDialogFocus } from "../../test/dialogFocus";
import { UNAVAILABLE_REASON } from "../../utils/disabledReason";
import { CommandPaletteView } from "./CommandPaletteView";
import * as stories from "./CommandPaletteView.stories";
import {
  PALETTE_GESTURES,
  type PaletteCommand,
  type PaletteEntry,
} from "./paletteSearch";

const COMMANDS: PaletteCommand[] = [
  {
    id: "transport.togglePlay",
    label: "Play / pause",
    category: "transport",
    shortcut: "Space",
    defaultKey: " ",
    disabledReason: null,
  },
  {
    id: "edit.bladeCut",
    label: "Blade cut",
    category: "edit",
    shortcut: "Mod+K",
    defaultKey: "K",
    note: "Mod+K cuts; K alone pauses and returns",
    disabledReason: null,
  },
  {
    id: "export.deliverables",
    label: "Export deliverables…",
    category: "ui",
    shortcut: "⌘E",
    defaultKey: "E",
    disabledReason: null,
  },
  {
    id: "help.diagnosticsBundle",
    label: "Export diagnostics…",
    category: "ui",
    shortcut: null,
    disabledReason: "Project create/open is host-only",
  },
];

const groupNames = () =>
  screen
    .queryAllByRole("group")
    .map(
      (g) =>
        document.getElementById(g.getAttribute("aria-labelledby") ?? "")
          ?.textContent,
    );

const HELP_COMMAND: PaletteCommand = {
  id: "help.diagnosticsBundle",
  label: "Export diagnostics…",
  category: "ui",
  shortcut: null,
  group: "help",
  disabledReason: null,
};

const ENTRIES: PaletteEntry[] = [
  {
    id: "project:/p/Show",
    group: "projects",
    label: "Season Finale",
    context: "Ready",
    verb: "Open",
    commandId: "project.open",
    args: { path: "/p/Show" },
  },
  {
    id: "person:c1",
    group: "people",
    label: "Ana",
    context: "editor",
    verb: "Follow",
    commandId: "presence.follow",
    args: { clientId: "c1" },
  },
  {
    id: "chapter:62:Intro",
    group: "chapters",
    label: "Intro",
    context: "1:02",
    verb: "Go to",
    commandId: "transport.seek",
    args: { sec: 62 },
  },
];

function renderPalette(
  overrides: Partial<Parameters<typeof CommandPaletteView>[0]> = {},
) {
  const props = {
    open: true,
    commands: COMMANDS,
    onClose: vi.fn(),
    onRun: vi.fn(),
    onRemap: vi.fn(),
    ...overrides,
  };
  return { ...render(<CommandPaletteView {...props} />), props };
}

describe("CommandPaletteView", () => {
  it("keeps one section per run when a category repeats, across query changes", async () => {
    const user = userEvent.setup();
    const cmd = (
      id: string,
      label: string,
      category: PaletteCommand["category"],
    ): PaletteCommand => ({
      id,
      label,
      category,
      shortcut: null,
      disabledReason: null,
    });
    renderPalette({
      commands: [
        cmd("a", "Alpha", "transport"),
        cmd("b", "Bravo", "view"),
        cmd("c", "Charlie", "edit"),
        cmd("d", "Delta", "view"),
      ],
      entries: ENTRIES,
    });
    const labels = () =>
      screen
        .getAllByRole("group")
        .map(
          (g) =>
            document.getElementById(g.getAttribute("aria-labelledby") ?? "")
              ?.textContent,
        );
    expect(labels()).toEqual([
      "Transport",
      "View",
      "Edit",
      "View",
      "Projects",
      "People",
      "Chapters",
    ]);
    const search = screen.getByRole("combobox");
    await user.type(search, "alp");
    expect(screen.getAllByRole("option")).toHaveLength(1);
    expect(screen.queryAllByRole("group")).toHaveLength(0);
    await user.clear(search);
    expect(labels()).toHaveLength(7);
    expect(screen.getAllByRole("option")).toHaveLength(7);
    const ids = screen.getAllByRole("option").map((o) => o.id);
    expect(new Set(ids).size).toBe(ids.length);
  });

  it("renders nothing when closed", () => {
    renderPalette({ open: false });
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("groups commands under readable category names and passes axe", async () => {
    const { baseElement } = renderPalette();
    const dialog = screen.getByRole("dialog", {
      name: "Commands and shortcuts",
    });
    const listbox = within(dialog).getByRole("listbox", { name: "Commands" });
    expect(
      within(listbox)
        .getAllByRole("group")
        .map((g) => g.getAttribute("aria-labelledby"))
        .map((id) => document.getElementById(id ?? "")?.textContent),
    ).toEqual(["Transport", "Edit", "App"]);
    expect(
      within(listbox).getByRole("option", { name: "Play / pause Space" }),
    ).not.toHaveAttribute("aria-disabled");
    await expectNoA11yViolations(baseElement);
  });

  it("focuses Search on open", async () => {
    renderPalette();
    await waitForDialogFocus();
    expect(
      screen.getByRole("combobox", { name: "Search commands" }),
    ).toHaveFocus();
  });

  describe("focus on open", () => {
    const searchBox = () =>
      screen.getByRole("combobox", { name: "Search commands" });
    const closeButton = () => screen.getByRole("button", { name: "Close" });

    it("starts on Close, not in a text field, when focusSearchOnOpen is false", async () => {
      renderPalette({ focusSearchOnOpen: false });
      await waitForDialogFocus();
      expect(closeButton()).toHaveFocus();
      expect(searchBox()).not.toHaveFocus();
      expect(["INPUT", "TEXTAREA"]).not.toContain(
        document.activeElement?.tagName,
      );
    });

    it("focuses Search and starts a search on a click when Close had focus first", async () => {
      const user = userEvent.setup();
      renderPalette({ focusSearchOnOpen: false });
      await waitForDialogFocus();
      expect(searchBox()).not.toHaveFocus();
      await user.click(searchBox());
      expect(searchBox()).toHaveFocus();
      await user.keyboard("export");
      expect(screen.getByRole("status")).toHaveTextContent("2 commands");
    });

    it("reads the prop once per open, so a later change does not move focus", async () => {
      const { rerender, props } = renderPalette({ focusSearchOnOpen: true });
      await waitForDialogFocus();
      rerender(<CommandPaletteView {...props} focusSearchOnOpen={false} />);
      await act(
        () => new Promise<void>((done) => requestAnimationFrame(() => done())),
      );
      expect(searchBox()).toHaveFocus();
    });

    it("keeps Close focused when the prop turns true while a touch-opened palette is open", async () => {
      const { rerender, props } = renderPalette({ focusSearchOnOpen: false });
      await waitForDialogFocus();
      rerender(<CommandPaletteView {...props} focusSearchOnOpen={true} />);
      await act(
        () => new Promise<void>((done) => requestAnimationFrame(() => done())),
      );
      expect(closeButton()).toHaveFocus();
      expect(searchBox()).not.toHaveFocus();
      expect(props.onClose).not.toHaveBeenCalled();
    });

    it("focuses Search when a palette closed after a touch open reopens with the prop true", async () => {
      const { rerender, props } = renderPalette({ focusSearchOnOpen: false });
      await waitForDialogFocus();
      expect(closeButton()).toHaveFocus();
      rerender(
        <CommandPaletteView
          {...props}
          open={false}
          focusSearchOnOpen={false}
        />,
      );
      rerender(
        <CommandPaletteView {...props} open={true} focusSearchOnOpen={true} />,
      );
      await waitForDialogFocus();
      expect(searchBox()).toHaveFocus();
    });

    it("reads the prop again on each reopen", async () => {
      const { rerender, props } = renderPalette({ focusSearchOnOpen: true });
      await waitForDialogFocus();
      rerender(
        <CommandPaletteView {...props} open={false} focusSearchOnOpen={true} />,
      );
      rerender(
        <CommandPaletteView {...props} open={true} focusSearchOnOpen={false} />,
      );
      await waitForDialogFocus();
      expect(closeButton()).toHaveFocus();
    });

    it("closes on Escape and keeps Tab inside the panel from Close", async () => {
      const user = userEvent.setup();
      render(<button type="button">Outside</button>);
      const outside = screen.getByRole("button", { name: "Outside" });
      const { props } = renderPalette({ focusSearchOnOpen: false });
      await waitForDialogFocus();
      const dialog = screen.getByRole("dialog");
      const inside = () =>
        dialog.contains(document.activeElement) &&
        document.activeElement !== outside;
      await user.keyboard("{Tab}");
      expect(inside()).toBe(true);
      expect(closeButton()).not.toHaveFocus();
      // The body is a stop of its own only while it scrolls (#6510); jsdom lays
      // nothing out, so Tab from Close reaches Search at once.
      expect(searchBox()).toHaveFocus();
      for (let i = 0; i < 8; i++) {
        await user.keyboard("{Tab}");
        expect(inside()).toBe(true);
      }
      closeButton().focus();
      for (let i = 0; i < 8; i++) {
        await user.keyboard("{Shift>}{Tab}{/Shift}");
        expect(inside()).toBe(true);
      }
      closeButton().focus();
      await user.keyboard("{Escape}");
      expect(props.onClose).toHaveBeenCalledTimes(1);
    });

    it("returns focus to Search after a remap from a touch-opened palette", async () => {
      const user = userEvent.setup();
      const { props } = renderPalette({ focusSearchOnOpen: false });
      await waitForDialogFocus();
      expect(closeButton()).toHaveFocus();
      expect(searchBox()).not.toHaveFocus();
      await user.click(searchBox());
      await user.keyboard("blade");
      await user.keyboard("{Tab}");
      expect(screen.getByLabelText("Remap Blade cut")).toHaveFocus();
      await user.keyboard("B{Enter}");
      expect(props.onRemap).toHaveBeenCalledWith("edit.bladeCut", "B");
      expect(searchBox()).toHaveFocus();
    });
  });

  it("includes the visible palette label with searched category and shortcut, and runs the top match", async () => {
    const user = userEvent.setup();
    const { props, baseElement } = renderPalette();
    await waitForDialogFocus();
    const search = screen.getByRole("combobox", { name: "Search commands" });
    await user.type(search, "export");
    expect(screen.getByRole("status")).toHaveTextContent(
      "2 commands. Enter runs Export deliverables…. Tab remaps",
    );
    const top = screen.getByRole("option", { name: /^Export deliverables…/ });
    expect(top).toHaveAccessibleName("Export deliverables… App ⌘E");
    expect(top).toHaveTextContent(/^Export deliverables… App ⌘E$/);
    const unavailable = screen.getByRole("option", {
      name: /^Export diagnostics…/,
    });
    expect(unavailable).toHaveAccessibleName(
      "Export diagnostics… App Project create/open is host-only",
    );
    expect(unavailable).toHaveTextContent(
      /^Export diagnostics… App Project create\/open is host-only$/,
    );
    expect(top).toHaveAttribute("aria-selected", "true");
    expect(search).toHaveAttribute("aria-activedescendant", top.id);
    await expectNoA11yViolations(baseElement);
    await user.keyboard("{Enter}");
    expect(props.onRun).toHaveBeenCalledExactlyOnceWith("export.deliverables");
  });

  it("finds a command by a catalog keyword", async () => {
    const user = userEvent.setup();
    renderPalette({
      commands: COMMANDS.map((c) =>
        c.id === "export.deliverables" ? { ...c, keywords: ["mp3"] } : c,
      ),
    });
    await waitForDialogFocus();
    await user.type(
      screen.getByRole("combobox", { name: "Search commands" }),
      "mp3",
    );
    expect(screen.getByRole("status")).toHaveTextContent(
      "1 command. Enter runs Export deliverables…. Tab remaps",
    );
  });

  it("includes the visible palette label with a disabled reason and prevents running it", () => {
    const { props } = renderPalette();
    const row = screen.getByRole("option", {
      name: "Export diagnostics… Project create/open is host-only",
    });
    expect(row).toHaveAccessibleName(
      "Export diagnostics… Project create/open is host-only",
    );
    expect(row).toHaveTextContent(
      /^Export diagnostics… Project create\/open is host-only$/,
    );
    expect(row).toHaveAttribute("aria-disabled", "true");
    expect(row).toHaveAccessibleDescription("");
    row.click();
    expect(props.onRun).not.toHaveBeenCalled();
  });

  it("runs a command on click without taking focus from Search", async () => {
    const user = userEvent.setup();
    const { props } = renderPalette();
    await waitForDialogFocus();
    await user.click(
      screen.getByRole("option", {
        name: "Blade cut Mod+K Mod+K cuts; K alone pauses and returns",
      }),
    );
    expect(props.onRun).toHaveBeenCalledExactlyOnceWith("edit.bladeCut");
    expect(
      screen.getByRole("combobox", { name: "Search commands" }),
    ).toHaveFocus();
  });

  it("steps through every match with the arrows, unavailable ones included", async () => {
    const user = userEvent.setup();
    const { props } = renderPalette();
    await waitForDialogFocus();
    const search = screen.getByRole("combobox", { name: "Search commands" });
    const activeName = () =>
      document
        .getElementById(search.getAttribute("aria-activedescendant") ?? "")
        ?.querySelector(".command-palette-label")?.firstChild?.textContent;
    await user.type(search, "e");
    expect(activeName()).toBe("Export deliverables…");
    await user.keyboard("{ArrowDown}");
    expect(activeName()).toBe("Export diagnostics…");
    expect(screen.getByRole("status")).toHaveTextContent(
      "Export diagnostics… is unavailable: Project create/open is host-only",
    );
    await user.keyboard("{Enter}");
    expect(props.onRun).not.toHaveBeenCalled();
    await user.keyboard("{ArrowDown}");
    expect(activeName()).toBe("Play / pause");
    await user.keyboard("{ArrowUp}{ArrowUp}{ArrowUp}");
    expect(activeName()).toBe("Export deliverables…");
    expect(search).toHaveFocus();
  });

  it("runs nothing on Enter while browsing until a command is picked", async () => {
    const user = userEvent.setup();
    const { props } = renderPalette();
    await waitForDialogFocus();
    const search = screen.getByRole("combobox", { name: "Search commands" });
    expect(search).not.toHaveAttribute("aria-activedescendant");
    await user.keyboard("{Enter}");
    expect(props.onRun).not.toHaveBeenCalled();
    await user.keyboard("{ArrowDown}");
    expect(screen.getByRole("status")).toHaveTextContent(
      "Enter runs Play / pause. Tab remaps",
    );
    await user.keyboard("{Enter}");
    expect(props.onRun).toHaveBeenCalledExactlyOnceWith("transport.togglePlay");
  });

  it("offers Clear search when nothing matches", async () => {
    const user = userEvent.setup();
    renderPalette();
    await waitForDialogFocus();
    const search = screen.getByRole("combobox", { name: "Search commands" });
    await user.type(search, "xylophone");
    expect(
      screen.getByText("No commands match “xylophone”."),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Clear search" }));
    expect(search).toHaveValue("");
    expect(search).toHaveFocus();
    expect(
      screen.getByRole("option", { name: "Play / pause Space" }),
    ).toBeTruthy();
  });

  it("includes the visible palette label with its shortcut and collision note", () => {
    renderPalette();
    const row = screen.getByRole("option", {
      name: "Blade cut Mod+K Mod+K cuts; K alone pauses and returns",
    });
    expect(row).toHaveAccessibleName(
      "Blade cut Mod+K Mod+K cuts; K alone pauses and returns",
    );
    expect(row).toHaveTextContent(
      /^Blade cut Mod\+K Mod\+K cuts; K alone pauses and returns$/,
    );
    expect(row).toHaveAccessibleDescription("");
  });

  it("opens with Search first and no help sentence, remap checkbox or Gestures button", async () => {
    renderPalette();
    await waitForDialogFocus();
    expect(screen.queryByText(/anytime/)).toBeNull();
    expect(screen.queryByLabelText("Show remaps")).toBeNull();
    expect(screen.queryByRole("button", { name: "Gestures" })).toBeNull();
    expect(
      screen.getByRole("combobox", { name: "Search commands" }),
    ).toHaveFocus();
  });

  it("hands Escape to the owner", async () => {
    const user = userEvent.setup();
    const { props } = renderPalette();
    await waitForDialogFocus();
    await user.keyboard("{Escape}");
    expect(props.onClose).toHaveBeenCalled();
  });

  describe("Tab remap", () => {
    async function openBladeField() {
      const user = userEvent.setup();
      const view = renderPalette();
      await waitForDialogFocus();
      const search = screen.getByRole("combobox", { name: "Search commands" });
      await user.type(search, "blade");
      await user.keyboard("{Tab}");
      return { user, search, ...view };
    }

    it("opens the key field in the row and saves the trimmed key on Enter", async () => {
      const { user, search, props } = await openBladeField();
      expect(screen.getByLabelText("Remap Blade cut")).toHaveFocus();
      expect(search).toHaveAttribute("aria-expanded", "false");
      expect(screen.queryAllByRole("option")).toHaveLength(0);
      await user.keyboard(" B {Enter}");
      expect(props.onRemap).toHaveBeenCalledTimes(1);
      expect(props.onRemap).toHaveBeenCalledWith("edit.bladeCut", "B");
      expect(screen.queryByLabelText("Remap Blade cut")).toBeNull();
      expect(search).toHaveFocus();
      expect(search).toHaveAttribute(
        "aria-activedescendant",
        screen.getByRole("option", { name: /^Blade cut/ }).id,
      );
    });

    it("leaves an input method's own Enter to it", async () => {
      const { search, props } = await openBladeField();
      const remap = screen.getByLabelText("Remap Blade cut");
      fireEvent.keyDown(remap, {
        key: "Enter",
        keyCode: 229,
      });
      expect(remap).toBeVisible();
      fireEvent.keyDown(remap, { key: "Escape" });
      fireEvent.keyDown(search, { key: "Enter", keyCode: 229 });
      expect(props.onRun).not.toHaveBeenCalled();
    });

    it("keeps the palette open and saves nothing on Escape", async () => {
      const { user, search, props } = await openBladeField();
      await user.keyboard("B{Escape}");
      expect(props.onRemap).not.toHaveBeenCalled();
      expect(props.onClose).not.toHaveBeenCalled();
      expect(screen.queryByLabelText("Remap Blade cut")).toBeNull();
      expect(search).toHaveFocus();
    });

    it("saves nothing when Tab or Enter leaves an untouched field, and restores the default from a cleared one", async () => {
      const { user, search, props } = await openBladeField();
      await user.keyboard("{Tab}");
      expect(props.onRemap).not.toHaveBeenCalled();
      expect(screen.queryByLabelText("Remap Blade cut")).toBeNull();
      await user.keyboard("{Tab}");
      await user.keyboard("{Enter}");
      expect(props.onRemap).not.toHaveBeenCalled();
      expect(search).toHaveFocus();
      await user.keyboard("{Tab}");
      await user.keyboard("B{Backspace}{Enter}");
      expect(props.onRemap).toHaveBeenCalledTimes(1);
      expect(props.onRemap).toHaveBeenCalledWith("edit.bladeCut", "");
    });

    it("opens the field in the row Tab was pressed on when the command is also in Recent", async () => {
      const user = userEvent.setup();
      renderPalette({ recent: ["edit.bladeCut"] });
      await waitForDialogFocus();
      const search = screen.getByRole("combobox");
      const edit = within(screen.getByRole("group", { name: "Edit" }));
      const inCategory = edit.getByRole("option", { name: /^Blade cut/ });
      for (
        let i = 0;
        i < 6 && search.getAttribute("aria-activedescendant") !== inCategory.id;
        i++
      ) {
        await user.keyboard("{ArrowDown}");
      }
      expect(search).toHaveAttribute("aria-activedescendant", inCategory.id);
      await user.keyboard("{Tab}");
      const field = screen.getByLabelText("Remap Blade cut");
      expect(field.closest('[role="group"]')).toHaveAccessibleName("Edit");
      expect(
        within(screen.getByRole("group", { name: "Recent" })).queryByLabelText(
          "Remap Blade cut",
        ),
      ).toBeNull();
    });

    it("does not pull focus back to Search when a click elsewhere blurs the field", async () => {
      const { user, search, props } = await openBladeField();
      await user.click(screen.getByRole("button", { name: "Close" }));
      expect(props.onRemap).not.toHaveBeenCalled();
      expect(screen.queryByLabelText("Remap Blade cut")).toBeNull();
      expect(search).not.toHaveFocus();
    });

    it("remaps the key of a command that cannot run now", async () => {
      const user = userEvent.setup();
      const { props } = renderPalette({
        commands: [
          { ...at(COMMANDS, 1), disabledReason: "Needs a selection." },
        ],
      });
      await waitForDialogFocus();
      await user.keyboard("{ArrowDown}");
      expect(screen.getByRole("status")).toHaveTextContent(
        "Blade cut is unavailable: Needs a selection. Tab remaps",
      );
      await user.keyboard("{Tab}B{Enter}");
      expect(props.onRemap).toHaveBeenCalledExactlyOnceWith(
        "edit.bladeCut",
        "B",
      );
    });

    it("commits a typed key when Tab leaves the field", async () => {
      const { user, props } = await openBladeField();
      await user.keyboard("B{Tab}");
      expect(props.onRemap).toHaveBeenCalledTimes(1);
      expect(props.onRemap).toHaveBeenCalledWith("edit.bladeCut", "B");
    });

    it("does not open a field on an unkeyed command or an entry", async () => {
      const user = userEvent.setup();
      renderPalette({ entries: ENTRIES });
      await waitForDialogFocus();
      const search = screen.getByRole("combobox", { name: "Search commands" });
      await user.type(search, "diagnostics");
      await user.keyboard("{ArrowDown}{Tab}");
      expect(screen.queryByRole("textbox")).toBeNull();
      await user.clear(search);
      await user.type(search, "ana");
      expect(screen.getByRole("status").textContent).toBe(
        "1 result. Enter: Follow Ana",
      );
    });

    it("names Tab on a keyed row in the status line", async () => {
      const user = userEvent.setup();
      renderPalette();
      await waitForDialogFocus();
      await user.type(screen.getByRole("combobox"), "blade");
      expect(screen.getByRole("status").textContent).toBe(
        "1 command. Enter runs Blade cut. Tab remaps",
      );
    });
  });

  it("clears the search and any open key field when it reopens", async () => {
    const user = userEvent.setup();
    const { props, rerender } = renderPalette();
    await waitForDialogFocus();
    await user.type(
      screen.getByRole("combobox", { name: "Search commands" }),
      "blade",
    );
    await user.keyboard("{Tab}");
    expect(screen.getByLabelText("Remap Blade cut")).toBeTruthy();
    rerender(<CommandPaletteView {...props} open={false} />);
    rerender(<CommandPaletteView {...props} open />);
    expect(
      screen.getByRole("combobox", { name: "Search commands" }),
    ).toHaveValue("");
    expect(screen.queryByLabelText("Remap Blade cut")).toBeNull();
  });

  it("shows Recent first when Search is empty, skipping unavailable and unknown ids", () => {
    renderPalette({
      entries: ENTRIES,
      recent: [
        "help.diagnosticsBundle",
        "gone",
        "chapter:62:Intro",
        "edit.bladeCut",
      ],
    });
    const recent = screen.getByRole("group", { name: "Recent" });
    expect(within(recent).getAllByRole("option")).toHaveLength(2);
    expect(within(recent).getByRole("option", { name: /^Intro/ })).toBeTruthy();
    expect(
      within(recent).getByRole("option", { name: /^Blade cut/ }),
    ).toBeTruthy();
    expect(within(recent).queryByText("Export diagnostics…")).toBeNull();
  });

  it("caps Recent at five rows", () => {
    const many: PaletteCommand[] = Array.from({ length: 7 }, (_, i) => ({
      id: `cmd.${i}`,
      label: `Command ${i}`,
      category: "view",
      shortcut: null,
      disabledReason: null,
    }));
    renderPalette({ commands: many, recent: many.map((c) => c.id) });
    const recent = screen.getByRole("group", { name: "Recent" });
    expect(within(recent).getAllByRole("option")).toHaveLength(5);
  });

  it("says Nothing matches when entries exist and the search finds none", async () => {
    renderPalette({ entries: ENTRIES });
    await userEvent.setup().type(screen.getByRole("combobox"), "zzzz");
    expect(screen.getByText(/Nothing matches/).textContent).toContain("zzzz");
    expect(screen.queryByText(/No commands match/)).toBeNull();
  });

  it("shows no Recent group without recents or while searching", async () => {
    const { rerender, props } = renderPalette({ entries: ENTRIES });
    expect(screen.queryByRole("group", { name: "Recent" })).toBeNull();
    rerender(<CommandPaletteView {...props} recent={["edit.bladeCut"]} />);
    expect(screen.getByRole("group", { name: "Recent" })).toBeTruthy();
    await userEvent.setup().type(screen.getByRole("combobox"), "blade");
    expect(screen.queryByRole("group", { name: "Recent" })).toBeNull();
  });

  it("lists Projects, People and Chapters groups, hiding empty ones", () => {
    const { rerender, props } = renderPalette({ entries: ENTRIES });
    for (const name of ["Projects", "People", "Chapters"]) {
      expect(screen.getByRole("group", { name })).toBeTruthy();
    }
    rerender(
      <CommandPaletteView
        {...props}
        entries={ENTRIES.filter((e) => e.group === "chapters")}
      />,
    );
    expect(screen.queryByRole("group", { name: "Projects" })).toBeNull();
    expect(screen.queryByRole("group", { name: "People" })).toBeNull();
    expect(screen.getByRole("group", { name: "Chapters" })).toBeTruthy();
  });

  it("runs an entry by click and by arrow keys and Enter", async () => {
    const onRunEntry = vi.fn();
    const user = userEvent.setup();
    renderPalette({ entries: ENTRIES, onRunEntry });
    await user.click(screen.getByRole("option", { name: /^Intro/ }));
    expect(onRunEntry).toHaveBeenCalledWith(ENTRIES[2]);
    await user.type(screen.getByRole("combobox"), "ana");
    expect(screen.getByRole("status").textContent).toContain(
      "1 result. Enter: Follow Ana",
    );
    await user.keyboard("{Enter}");
    expect(onRunEntry).toHaveBeenLastCalledWith(ENTRIES[1]);
  });

  it("finds entries by their context and keeps arrow keys across groups", async () => {
    const user = userEvent.setup();
    renderPalette({ entries: ENTRIES });
    const box = screen.getByRole("combobox");
    await user.type(box, "1:02");
    expect(screen.getAllByRole("option")).toHaveLength(1);
    await user.clear(box);
    await user.keyboard("{ArrowUp}");
    const last = screen.getAllByRole("option").at(-1);
    expect(box.getAttribute("aria-activedescendant")).toBe(
      screen.getAllByRole("option")[0]?.id,
    );
    expect(last?.textContent).toContain("Intro");
    for (let i = 0; i < 20; i++) await user.keyboard("{ArrowDown}");
    expect(box.getAttribute("aria-activedescendant")).toBe(last?.id);
  });

  describe("Stages and Help groups, verb icons", () => {
    const stage = (
      id: string,
      label: string,
      overrides: Partial<PaletteCommand> = {},
    ): PaletteCommand => ({
      id: `stage.${id}`,
      label,
      category: "navigation",
      shortcut: null,
      group: "stages",
      disabledReason: null,
      ...overrides,
    });
    const GROUPED: PaletteCommand[] = [
      first(COMMANDS),
      {
        id: "stage.edit",
        label: "Go to Edit",
        category: "navigation",
        shortcut: "Ctrl+3",
        group: "stages",
        icon: "stage-edit",
        disabledReason: null,
      },
      stage("deliver", "Go to Deliver", {
        disabledReason: "Not available on this link",
      }),
      {
        id: "help.diagnosticsBundle",
        label: "Export diagnostics…",
        category: "ui",
        shortcut: null,
        group: "help",
        disabledReason: null,
      },
    ];

    it("lists Stages after the categories and Help last, off the category sections", () => {
      renderPalette({ commands: GROUPED, entries: ENTRIES });
      expect(groupNames()).toEqual([
        "Transport",
        "Stages",
        "Projects",
        "People",
        "Chapters",
        "Help",
      ]);
      const stages = within(screen.getByRole("group", { name: "Stages" }));
      expect(stages.getAllByRole("option")).toHaveLength(2);
      expect(
        stages.getByRole("option", { name: /Go to Deliver/ }),
      ).toHaveAttribute("aria-disabled", "true");
      expect(
        within(screen.getByRole("group", { name: "Help" })).getByRole(
          "option",
          { name: "Export diagnostics…" },
        ),
      ).toBeTruthy();
      const ids = screen.getAllByRole("option").map((o) => o.id);
      expect(new Set(ids).size).toBe(ids.length);
      expect(ids.every((id, i) => id.endsWith(`-opt-${i}`))).toBe(true);
    });

    it("with leadGroup lists Help first and arms no row, so Enter runs nothing; searching lists flat", async () => {
      const user = userEvent.setup();
      const { props } = renderPalette({ commands: GROUPED, leadGroup: "help" });
      expect(groupNames()).toEqual(["Help", "Transport", "Stages"]);
      const search = screen.getByRole("combobox", { name: "Search commands" });
      expect(search).not.toHaveAttribute("aria-activedescendant");
      await user.keyboard("{Enter}");
      expect(props.onRun).not.toHaveBeenCalled();
      await user.type(search, "export");
      expect(
        screen.getByRole("option", { name: "Export diagnostics… Help" }),
      ).toBeTruthy();
    });

    it("runs a stage command through onRun and refuses a gated one", async () => {
      const user = userEvent.setup();
      const { props } = renderPalette({ commands: GROUPED });
      await user.click(screen.getByRole("option", { name: /Go to Deliver/ }));
      expect(props.onRun).not.toHaveBeenCalled();
      await user.click(screen.getByRole("option", { name: /Go to Edit/ }));
      expect(props.onRun).toHaveBeenCalledWith("stage.edit");
    });

    it("hides the Stages group when no stage command is listed", () => {
      renderPalette({ commands: [first(COMMANDS)] });
      expect(groupNames()).toEqual(["Transport"]);
    });

    it("keeps Stages and Help commands in the flat search results, labelled by group", async () => {
      const user = userEvent.setup();
      renderPalette({ commands: GROUPED });
      await user.type(screen.getByRole("combobox"), "diagnostics");
      expect(screen.queryAllByRole("group")).toHaveLength(0);
      expect(
        screen.getByRole("option", { name: "Export diagnostics… Help" }),
      ).toBeTruthy();
      await user.clear(screen.getByRole("combobox"));
      await user.type(screen.getByRole("combobox"), "go to ed");
      expect(
        screen.getByRole("option", { name: /Go to Edit Stages/ }),
      ).toBeTruthy();
    });

    it("draws no key hint when showKeyHints is false", () => {
      renderPalette({ commands: GROUPED, showKeyHints: false });
      const edit = screen.getByRole("option", { name: /Go to Edit/ });
      expect(edit.querySelector("kbd")).toBeNull();
      expect(edit).toHaveAccessibleName("Go to Edit");
    });

    it("draws the verb icon as a decorative SVG and keeps the option name unchanged", () => {
      renderPalette({ commands: GROUPED });
      const edit = screen.getByRole("option", { name: /Go to Edit/ });
      expect(edit.querySelector("svg.command-palette-icon")).toHaveAttribute(
        "aria-hidden",
        "true",
      );
      expect(edit).toHaveAccessibleName("Go to Edit Ctrl+3");
      expect(edit.querySelector("kbd")).toHaveTextContent("Ctrl+3");
      expect(
        screen
          .getByRole("option", { name: /Go to Deliver/ })
          .querySelector("svg"),
      ).toBeNull();
    });
  });

  describe("Gestures rows", () => {
    it("lists one non-option row per gesture after the listbox, only when passed", () => {
      const { unmount } = renderPalette({
        commands: [first(COMMANDS), HELP_COMMAND],
        entries: ENTRIES,
        gestures: PALETTE_GESTURES,
      });
      expect(groupNames()).toEqual([
        "Transport",
        "Projects",
        "People",
        "Chapters",
        "Help",
        "Gestures",
      ]);
      const group = screen.getByRole("group", { name: "Gestures" });
      expect(within(group).queryAllByRole("option")).toHaveLength(0);
      const rows = within(group).getAllByRole("listitem");
      expect(rows).toHaveLength(PALETTE_GESTURES.length);
      for (const row of rows) {
        expect(
          row.querySelectorAll(".command-palette-gesture-name"),
        ).toHaveLength(1);
        expect(
          row.querySelectorAll(".command-palette-gesture-result"),
        ).toHaveLength(1);
        expect(row.querySelector(".command-palette-note")).toBeNull();
      }
      unmount();
      renderPalette({ entries: ENTRIES });
      expect(groupNames()).not.toContain("Gestures");
    });

    it("lists two-finger Undo as an optional ShareCut shortcut among the gesture rows", () => {
      renderPalette({ gestures: PALETTE_GESTURES });
      const rows = within(
        screen.getByRole("group", { name: "Gestures" }),
      ).getAllByRole("listitem");
      expect(rows[0]).toHaveTextContent("Two-finger tap: Undo");
      expect(first(rows).textContent).toBe("Two-finger tap: Undo");
    });

    it("finds a gesture by name; the row is not an option, is skipped by the arrows and Enter does nothing", async () => {
      const user = userEvent.setup();
      const { props } = renderPalette({
        entries: ENTRIES,
        gestures: PALETTE_GESTURES,
      });
      await user.type(screen.getByRole("combobox"), "pinch");
      expect(screen.queryAllByRole("option")).toHaveLength(0);
      expect(screen.getAllByRole("listitem")).toHaveLength(1);
      expect(screen.getByRole("status").textContent).toBe("1 result");
      await user.keyboard("{ArrowDown}{Enter}");
      await user.click(screen.getByRole("listitem"));
      expect(props.onRun).not.toHaveBeenCalled();
      expect(props.onClose).not.toHaveBeenCalled();
    });

    it("leads with Help on Home and keeps Gestures last", () => {
      renderPalette({
        commands: [first(COMMANDS), HELP_COMMAND],
        leadGroup: "help",
        gestures: PALETTE_GESTURES,
      });
      expect(groupNames()).toEqual(["Help", "Transport", "Gestures"]);
    });

    it("keeps a greyed row's description, note, and reason ordered in its accessible name for WCAG 2.5.3", async () => {
      const { container } = renderPalette({
        commands: [
          first(COMMANDS),
          {
            ...at(COMMANDS, 1),
            description: "Zoom the timeline to the selection",
            disabledReason: "Nothing selected",
          },
        ],
      });
      const option = screen.getByRole("option", { name: /Blade cut/ });
      expect(option).toHaveAttribute("aria-disabled", "true");
      const note = option.querySelector<HTMLElement>(
        ".command-palette-description",
      );
      const reason = option.querySelector<HTMLElement>(
        ".command-palette-reason",
      );
      expect(note?.textContent).toBe("Zoom the timeline to the selection");
      expect(reason?.textContent).toBe("Nothing selected");
      expect(option).not.toHaveAttribute("aria-describedby");
      const shared = option.querySelector<HTMLElement>(
        ".command-palette-note:not(.command-palette-description):not(.command-palette-reason)",
      );
      const follows = (a: Node, b: Node) =>
        Boolean(
          a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING,
        );
      expect(follows(note!, shared!)).toBe(true);
      expect(follows(shared!, reason!)).toBe(true);
      const labelled = option.getAttribute("aria-labelledby") ?? "";
      expect(labelled).toContain(note!.id);
      expect(labelled).toContain(shared!.id);
      expect(labelled).toContain(reason!.id);
      expect(option).toHaveAccessibleName(/Zoom the timeline to the selection/);
      expect(option).toHaveAccessibleName(/Nothing selected/);
      await expectNoA11yViolations(container, [
        { id: "label-content-name-mismatch", enabled: true },
      ]);
    });

    it.each(["", "   "])(
      "treats blank disabledReason %j as disabled with UNAVAILABLE_REASON and wires aria-labelledby",
      async (blank) => {
        const user = userEvent.setup();
        const { props } = renderPalette({
          commands: [
            first(COMMANDS),
            { ...at(COMMANDS, 1), disabledReason: blank },
          ],
        });
        const option = screen.getByRole("option", { name: /Blade cut/ });
        expect(option).toHaveAttribute("aria-disabled", "true");
        expect(option).toHaveTextContent(UNAVAILABLE_REASON);
        const note = within(option).getByText(UNAVAILABLE_REASON);
        expect(option.getAttribute("aria-labelledby")).toContain(note.id);
        await user.click(option);
        await user.type(screen.getByRole("combobox"), "blade");
        await user.keyboard("{ArrowDown}{Enter}");
        expect(props.onRun).not.toHaveBeenCalled();
      },
    );
  });

  it("arms the unavailable command whose exact name was typed, so Enter runs nothing else", async () => {
    const user = userEvent.setup();
    const cmd = (id: string, label: string, extra = {}): PaletteCommand => ({
      id,
      label,
      category: "history",
      shortcut: null,
      disabledReason: null,
      ...extra,
    });
    const { props } = renderPalette({
      commands: [
        cmd("open", "Open history", { description: "Shows undo steps" }),
        cmd("undo", "Undo", { disabledReason: "Nothing to undo" }),
      ],
    });
    await waitForDialogFocus();
    await user.type(screen.getByRole("combobox"), "undo");
    expect(screen.getByRole("option", { name: /^Undo/ })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    expect(screen.getByRole("status")).toHaveTextContent(
      "Undo is unavailable: Nothing to undo",
    );
    await user.keyboard("{Enter}");
    expect(props.onRun).not.toHaveBeenCalled();
  });
});

setProjectAnnotations(preview);

const {
  Empty,
  Groups,
  HomeHelp,
  Recent,
  Search,
  NoMatch,
  Phone,
  GesturesHome,
} = composeStories({
  ...stories,
  Phone: { ...stories.Phone, play: undefined },
  Recent: { ...stories.Recent, play: undefined },
  Remap: { ...stories.Remap, play: undefined },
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

describe("CommandPaletteView stories", () => {
  it("greys unavailable rows and runs only an available one", async () => {
    await runStory(Empty);

    const dialog = document.querySelector<HTMLElement>(
      '[role="dialog"]',
    ) as HTMLElement;
    await waitFor(() =>
      expect(within(dialog).getByText("Fit session width")).toBeVisible(),
    );
    expect(
      within(dialog).getByRole("option", {
        name: "Report a problem… Project create/open is host-only",
      }),
    ).toHaveAttribute("aria-disabled", "true");
    const range = within(dialog).getByRole("option", {
      name: "Select a range A range is already selected",
    });
    expect(range).toHaveAttribute("aria-disabled", "true");
    await userEvent.click(range);
    expect(Empty.args.onRun).not.toHaveBeenCalled();
    await userEvent.click(
      within(dialog).getByRole("option", { name: "Fit session width \\" }),
    );
    expect(Empty.args.onRun).toHaveBeenCalledWith("view.fit");
  });

  it("groups stages, entries and gestures and runs what is picked", async () => {
    await runStory(Groups);

    const dialog = document.querySelector<HTMLElement>(
      '[role="dialog"]',
    ) as HTMLElement;
    for (const name of [
      "Stages",
      "Projects",
      "People",
      "Chapters",
      "Gestures",
      "Help",
    ]) {
      await waitFor(() =>
        expect(within(dialog).getByRole("group", { name })).toBeVisible(),
      );
    }
    expect(
      within(dialog).getByRole("option", {
        name: "Go to Deliver Ctrl+5 Not available on this link",
      }),
    ).toHaveAttribute("aria-disabled", "true");
    await userEvent.click(
      within(dialog).getByRole("option", { name: "Go to Edit Ctrl+3" }),
    );
    expect(Groups.args.onRun).toHaveBeenCalledWith("stage.edit");
    await userEvent.click(
      within(dialog).getByRole("option", { name: "Cold open 1:02" }),
    );
    expect(Groups.args.onRunEntry).toHaveBeenCalledWith(
      Groups.args.entries?.[2],
    );
    const gestures = within(dialog).getByRole("group", { name: "Gestures" });
    expect(within(gestures).queryAllByRole("option")).toHaveLength(0);
    const undo = within(gestures).getAllByRole("listitem")[0];
    if (!undo) throw new Error("Expected gesture list item");
    expect(undo).toHaveTextContent("Two-finger tap: Undo");
    await userEvent.click(undo);
    expect(Groups.args.onRun).toHaveBeenCalledTimes(1);
  });

  it("leads with Help on Home", async () => {
    await runStory(HomeHelp);

    const dialog = document.querySelector<HTMLElement>(
      '[role="dialog"]',
    ) as HTMLElement;
    await waitFor(() =>
      expect(within(dialog).getByRole("group", { name: "Help" })).toBeVisible(),
    );
    expect(within(dialog).queryByText("Play / pause")).toBeNull();
    await userEvent.click(
      within(dialog).getByRole("option", { name: "Guides" }),
    );
    expect(HomeHelp.args.onRun).toHaveBeenCalledWith("help.guides");
  });

  it("shows Recent until Search has text", async () => {
    await runStory(Recent);
    await openDialogViaLauncher(
      document.body,
      "Open commands and shortcuts",
      "Commands and shortcuts",
    );

    const dialog = document.querySelector<HTMLElement>(
      '[role="dialog"]',
    ) as HTMLElement;
    const recent = within(dialog).getByRole("group", { name: "Recent" });
    expect(within(recent).getAllByRole("option")).toHaveLength(2);
    await userEvent.type(
      within(dialog).getByRole("combobox", { name: "Search commands" }),
      "fit",
    );
    expect(within(dialog).queryByRole("group", { name: "Recent" })).toBeNull();
  });

  it("announces the single match and runs it on Enter", async () => {
    await runStory(Search);

    const dialog = document.querySelector<HTMLElement>(
      '[role="dialog"]',
    ) as HTMLElement;
    expect(within(dialog).getByRole("status")).toHaveTextContent(
      "1 command. Enter runs Export deliverables…. Tab remaps",
    );
    expect(within(dialog).queryByText("Split at playhead")).toBeNull();
    await userEvent.keyboard("{Enter}");
    expect(Search.args.onRun).toHaveBeenCalledWith("export.deliverables");
  });

  it("offers Clear search on a miss", async () => {
    await runStory(NoMatch);

    const dialog = document.querySelector<HTMLElement>(
      '[role="dialog"]',
    ) as HTMLElement;
    await waitFor(() =>
      expect(
        within(dialog).getByRole("button", { name: "Clear search" }),
      ).toBeVisible(),
    );
  });

  it("starts on Close on a phone and focuses Search on a click", async () => {
    await runStory(Phone);
    await openDialogViaLauncher(
      document.body,
      "Open commands and shortcuts",
      "Commands and shortcuts",
    );

    const dialog = document.querySelector<HTMLElement>(
      '[role="dialog"]',
    ) as HTMLElement;
    await waitFor(() =>
      expect(within(dialog).getByText("Play / pause")).toBeVisible(),
    );
    expect(
      within(dialog).getByRole("group", { name: "Gestures" }),
    ).toBeInTheDocument();
    await waitFor(() =>
      expect(
        within(dialog).getByRole("button", { name: "Close" }),
      ).toHaveFocus(),
    );
    const search = within(dialog).getByRole("combobox", {
      name: "Search commands",
    });
    expect(search).not.toHaveFocus();
    await userEvent.click(search);
    expect(search).toHaveFocus();
  });

  it("describes Home's own gestures", async () => {
    await runStory(GesturesHome);

    const rows = within(document.body).getAllByRole("listitem");
    expect(rows[0]).toHaveTextContent("Hold a project: Open its menu");
  });
});
