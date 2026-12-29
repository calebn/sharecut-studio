import type { Meta, StoryObj } from "@storybook/react-vite";
import { type ComponentProps, useState } from "react";
import { fn, userEvent, waitFor, within } from "storybook/test";
import { recordMobileViewport } from "../../record/recordStoryDecorator";
import { rootFontSize } from "../../storybook/largeText";
import { openDialogViaLauncher } from "../../storybook/openDialog";
import { isolatedStoryParameters } from "../../storybook/storyLayout";
import { Button } from "../../ui";
import { CommandPaletteView } from "./CommandPaletteView";
import {
  PALETTE_GESTURES,
  PALETTE_HOME_GESTURES,
  type PaletteCommand,
  type PaletteEntry,
} from "./paletteSearch";

/** Fixed, representative rows (the live adapter builds them from the catalog and keymap); commandPaletteRows.test.ts checks ids, labels, categories and default keys against both. */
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
    id: "transport.stop",
    label: "Pause and return",
    category: "transport",
    shortcut: "K",
    defaultKey: "K",
    disabledReason: null,
  },
  {
    id: "view.fit",
    label: "Fit session width",
    category: "view",
    shortcut: "\\",
    defaultKey: "\\",
    disabledReason: null,
  },
  {
    id: "edit.bladeCut",
    label: "Split at playhead",
    category: "edit",
    shortcut: "Mod+K",
    defaultKey: "K",
    note: "Mod+K cuts; K alone pauses and returns",
    disabledReason: null,
  },
  {
    id: "view.fitTracksHeight",
    label: "Fit tracks to window height",
    category: "view",
    shortcut: null,
    disabledReason: null,
  },
  {
    id: "export.bounce",
    label: "Export full mix",
    category: "ui",
    shortcut: null,
    defaultKey: undefined,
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
    id: "stage.edit",
    label: "Go to Edit",
    category: "navigation",
    shortcut: "Ctrl+3",
    defaultKey: "3",
    group: "stages",
    icon: "stage-edit",
    disabledReason: null,
  },
  {
    id: "stage.deliver",
    label: "Go to Deliver",
    category: "navigation",
    shortcut: "Ctrl+5",
    defaultKey: "5",
    group: "stages",
    icon: "send",
    disabledReason: "Not available on this link",
  },
  {
    id: "range.arm",
    label: "Select a range",
    category: "edit",
    shortcut: null,
    defaultKey: undefined,
    disabledReason: "A range is already selected",
  },
  {
    id: "help.diagnosticsBundle",
    label: "Report a problem…",
    category: "ui",
    shortcut: null,
    group: "help",
    disabledReason: "Project create/open is host-only",
  },
];

/** Representative Projects, People and Chapters rows (the live adapter is `paletteEntries`). */
const ENTRIES: PaletteEntry[] = [
  {
    id: "project:/episodes/finale",
    group: "projects",
    label: "Season finale",
    context: "Ready to deliver",
    verb: "Open",
    commandId: "project.open",
    args: { path: "/episodes/finale" },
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
    id: "chapter:62:Cold open",
    group: "chapters",
    label: "Cold open",
    context: "1:02",
    verb: "Go to",
    commandId: "transport.seek",
    args: { sec: 62 },
  },
];

const LAUNCHER = "Open commands and shortcuts";
const TITLE = "Commands and shortcuts";

function PalettePreview({
  initiallyOpen,
  ...args
}: ComponentProps<typeof CommandPaletteView> & { initiallyOpen: boolean }) {
  const [open, setOpen] = useState(initiallyOpen);
  return (
    <>
      <Button type="button" onClick={() => setOpen(true)}>
        {LAUNCHER}
      </Button>
      <CommandPaletteView
        {...args}
        open={open}
        onClose={() => {
          setOpen(false);
          args.onClose();
        }}
      />
    </>
  );
}

const meta: Meta<typeof CommandPaletteView> = {
  title: "Templates/CommandPalette",
  component: CommandPaletteView,
  tags: ["autodocs"],
  parameters: { ...isolatedStoryParameters, layout: "padded" },
  args: {
    open: false,
    commands: COMMANDS,
    onClose: fn(),
    onRun: fn(),
    onRemap: fn(),
    onRunEntry: fn(),
  },
  argTypes: { open: { control: false } },
  render: (args, context) => (
    <PalettePreview {...args} initiallyOpen={context.viewMode === "story"} />
  ),
};
export default meta;
type Story = StoryObj<typeof CommandPaletteView>;

export const Empty: Story = {
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    await openDialogViaLauncher(canvasElement, LAUNCHER, TITLE);
  },
};

export const Groups: Story = {
  args: { entries: ENTRIES, gestures: PALETTE_GESTURES },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    await openDialogViaLauncher(canvasElement, LAUNCHER, TITLE);
  },
};

const HOME_COMMANDS: PaletteCommand[] = [
  {
    id: "mcp.connect",
    label: "Connect agent…",
    category: "ui",
    shortcut: null,
    disabledReason: null,
  },
  {
    id: "help.diagnosticsBundle",
    label: "Report a problem…",
    category: "ui",
    shortcut: null,
    group: "help",
    disabledReason: null,
  },
  {
    id: "help.guides",
    label: "Guides",
    category: "ui",
    shortcut: null,
    group: "help",
    disabledReason: null,
  },
  {
    id: "models.open",
    label: "Manage models…",
    category: "ui",
    shortcut: null,
    disabledReason: null,
  },
];

export const HomeHelp: Story = {
  args: { commands: HOME_COMMANDS, leadGroup: "help" },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    await openDialogViaLauncher(canvasElement, LAUNCHER, TITLE);
  },
};

export const Recent: Story = {
  args: { entries: ENTRIES, recent: ["chapter:62:Cold open", "view.fit"] },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await openDialogViaLauncher(canvasElement, LAUNCHER, TITLE);
    await userEvent.type(
      within(dialog).getByRole("combobox", { name: "Search commands" }),
      "fit",
    );
  },
};

export const Search: Story = {
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await openDialogViaLauncher(canvasElement, LAUNCHER, TITLE);
    await userEvent.type(
      within(dialog).getByRole("combobox", { name: "Search commands" }),
      "deliverables",
    );
  },
};

export const NoMatch: Story = {
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await openDialogViaLauncher(canvasElement, LAUNCHER, TITLE);
    await userEvent.type(
      within(dialog).getByRole("combobox", { name: "Search commands" }),
      "xylophone",
    );
  },
};

export const Remap: Story = {
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await openDialogViaLauncher(canvasElement, LAUNCHER, TITLE);
    const search = within(dialog).getByRole("combobox", {
      name: "Search commands",
    });
    await userEvent.type(search, "split");
    await userEvent.keyboard("{Tab}");
    const input = await within(dialog).findByRole("textbox", {
      name: "Remap Split at playhead",
    });
    await waitFor(() => {
      if (document.activeElement !== input) {
        throw new Error("Focus has not landed");
      }
    });
    await userEvent.type(input, " B {Enter}");
    await waitFor(() => {
      if (document.activeElement !== search) {
        throw new Error("Focus has not landed");
      }
    });
  },
};

export const Phone: Story = {
  args: { gestures: PALETTE_GESTURES, focusSearchOnOpen: false },
  parameters: recordMobileViewport.parameters,
  globals: recordMobileViewport.globals,
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await openDialogViaLauncher(canvasElement, LAUNCHER, TITLE);
    const close = within(dialog).getByRole("button", { name: "Close" });
    await waitFor(() => {
      if (document.activeElement !== close) {
        throw new Error("Focus has not landed");
      }
    });
    await userEvent.click(
      within(dialog).getByRole("combobox", { name: "Search commands" }),
    );
  },
};

export const PhoneLargeText: Story = {
  args: { gestures: PALETTE_GESTURES, focusSearchOnOpen: false },
  parameters: recordMobileViewport.parameters,
  globals: recordMobileViewport.globals,
  beforeEach: rootFontSize(24),
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    await openDialogViaLauncher(canvasElement, LAUNCHER, TITLE);
  },
};

export const GesturesHome: Story = {
  args: {
    commands: HOME_COMMANDS,
    leadGroup: "help",
    gestures: PALETTE_HOME_GESTURES,
  },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    await openDialogViaLauncher(canvasElement, LAUNCHER, TITLE);
  },
};
