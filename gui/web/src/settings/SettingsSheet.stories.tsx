import type { Meta, StoryObj } from "@storybook/react-vite";
import { type ComponentProps } from "react";
import { expect, fn, userEvent, within } from "storybook/test";
import { isolatedStoryParameters } from "../storybook/storyLayout";
import { DialogLauncher } from "../test/DialogLauncher";
import { openDialogByLauncher, useArgState } from "../test/storyDialog";
import { storyByTip } from "../test/storyTip";
import { SettingsSheet } from "./SettingsSheet";

const openSheet = (canvasElement: HTMLElement) =>
  openDialogByLauncher(canvasElement, {
    launcherName: "Open settings",
    dialogName: "Settings",
  });

const FOLDER = "/Users/mira/Podcasts/The Long Way Round/ep-12";

function SettingsPreview({
  initiallyOpen,
  ...args
}: ComponentProps<typeof SettingsSheet> & { initiallyOpen: boolean }) {
  const [theme, setTheme] = useArgState(args.theme);
  return (
    <DialogLauncher label="Open settings" initiallyOpen={initiallyOpen}>
      {(open, close) => (
        <SettingsSheet
          {...args}
          open={open}
          theme={theme}
          onTheme={(next) => {
            setTheme(next);
            args.onTheme(next);
          }}
          onClose={() => {
            close();
            args.onClose();
          }}
        />
      )}
    </DialogLauncher>
  );
}

const meta: Meta<typeof SettingsSheet> = {
  title: "Stages/Settings/SettingsSheet",
  component: SettingsSheet,
  tags: ["autodocs"],
  parameters: {
    ...isolatedStoryParameters,
    layout: "padded",
    docs: {
      ...isolatedStoryParameters.docs,
      description: {
        component:
          "Settings from the app menu: Appearance (System, Light, Dark, shared with the Project menu), Saved in with Reveal in folder and Move… (desktop app only; after a confirmed move Open episode replaces them, and after a move whose outcome is unknown Reload and check does, with a note naming the original folder and a subfolder of the destination), the episode's Longest automatic join fade (0 to 200 ms in 5 ms steps; the reset dot returns to the app default; it limits only the fades ShareCut adds at joins), and the rows that open Models, and Commands and shortcuts. A 420 px sheet on the right of a desktop or tablet, a bottom sheet as tall as its rows on a phone. On Home there is no project, so Saved in, the join fade limit and Commands and shortcuts are absent. Rows act as they change; there is no Apply.",
      },
    },
  },
  args: {
    open: false,
    onClose: fn(),
    phone: false,
    theme: "system",
    onTheme: fn(),
    onOpenModels: fn(),
    onOpenSegments: fn(),
    onOpenShortcuts: fn(),
    savedIn: {
      folder: FOLDER,
      onReveal: fn(),
      onMove: fn(),
      revealing: false,
      error: null,
    },
    joinFadeLimit: {
      valueMs: 40,
      defaultMs: 40,
      onCommit: fn(),
      saving: false,
      error: null,
    },
  },
  argTypes: { open: { control: false } },
  render: (args, context) => (
    <SettingsPreview {...args} initiallyOpen={context.viewMode === "story"} />
  ),
};

export default meta;
type Story = StoryObj<typeof SettingsSheet>;

export const InProject: Story = {
  play: async ({ args, canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const sheet = await openSheet(canvasElement);
    await expect(storyByTip(sheet, FOLDER)).toBeVisible();
    await userEvent.click(within(sheet).getByRole("radio", { name: "Dark" }));
    await expect(args.onTheme).toHaveBeenCalledWith("dark");
    await expect(
      within(sheet).getByRole("radio", { name: "Dark" }),
    ).toBeChecked();
    await userEvent.click(
      within(sheet).getByRole("button", { name: "Reveal in folder" }),
    );
    await expect(args.savedIn?.onReveal).toHaveBeenCalledOnce();
    await userEvent.click(
      within(sheet).getByRole("button", { name: "Models" }),
    );
    await expect(args.onOpenModels).toHaveBeenCalledOnce();
    await userEvent.click(
      within(sheet).getByRole("button", { name: "Segment library" }),
    );
    await expect(args.onOpenSegments).toHaveBeenCalledOnce();
    await userEvent.click(
      within(sheet).getByRole("button", { name: "Commands and shortcuts" }),
    );
    await expect(args.onOpenShortcuts).toHaveBeenCalledOnce();
  },
};

export const Browser: Story = {
  args: {
    savedIn: { folder: FOLDER, revealing: false, error: null },
  },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const sheet = await openSheet(canvasElement);
    await expect(storyByTip(sheet, FOLDER)).toBeVisible();
    await expect(
      within(sheet).queryByRole("button", { name: "Reveal in folder" }),
    ).toBeNull();
  },
};

export const LongFolder: Story = {
  args: {
    savedIn: {
      folder:
        "/Users/mira/Library/Mobile Documents/com~apple~CloudDocs/Podcasts/The Long Way Round/Season 2/ep-12",
      onReveal: fn(),
      revealing: false,
      error: null,
    },
  },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const sheet = await openSheet(canvasElement);
    const path = within(sheet).getByText(/Season 2\/ep-12$/);
    await expect(path).toHaveAttribute(
      "data-tip",
      expect.stringContaining("CloudDocs"),
    );
    await expect(path.textContent).toContain("…");
  },
};

export const JoinFadeLimit: Story = {
  args: {
    joinFadeLimit: {
      valueMs: 120,
      defaultMs: 40,
      onCommit: fn(),
      saving: false,
      error: null,
    },
  },
  play: async ({ args, canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const sheet = await openSheet(canvasElement);
    const field = within(sheet).getByRole("spinbutton", {
      name: "Longest automatic join fade",
    });
    await expect(field).toHaveAttribute("aria-valuenow", "120");
    await expect(
      within(sheet).getByText(/Fades you set yourself are not limited/),
    ).toBeVisible();
    await userEvent.click(
      within(sheet).getByRole("button", {
        name: "Reset Longest automatic join fade to 40 ms",
      }),
    );
    await expect(args.joinFadeLimit?.onCommit).toHaveBeenCalledWith(40);
  },
};

export const JoinFadeLimitReadOnly: Story = {
  args: {
    joinFadeLimit: {
      valueMs: 40,
      defaultMs: 40,
      readOnlyReason:
        "This link can view, but not change, episode settings. Ask the host for an editor link.",
      saving: false,
      error: null,
    },
  },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const sheet = await openSheet(canvasElement);
    await expect(
      within(sheet).getByRole("spinbutton", {
        name: "Longest automatic join fade",
      }),
    ).toHaveAttribute("aria-readonly", "true");
    await expect(
      within(sheet).getByText(/can view, but not change/),
    ).toBeVisible();
  },
};

export const JoinFadeLimitRefused: Story = {
  args: {
    joinFadeLimit: {
      valueMs: 40,
      defaultMs: 40,
      onCommit: fn(),
      saving: false,
      error: "Longest automatic join fade must be between 0 and 200 ms.",
    },
  },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const sheet = await openSheet(canvasElement);
    await expect(
      within(sheet).getByText(/must be between 0 and 200 ms/),
    ).toBeVisible();
  },
};

export const Home: Story = {
  args: {
    savedIn: undefined,
    joinFadeLimit: undefined,
    onOpenShortcuts: undefined,
  },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const sheet = await openSheet(canvasElement);
    await expect(
      within(sheet).queryByRole("heading", { name: "Saved in" }),
    ).toBeNull();
    await expect(
      within(sheet).queryByRole("spinbutton", {
        name: "Longest automatic join fade",
      }),
    ).toBeNull();
    await expect(
      within(sheet).queryByRole("button", { name: "Commands and shortcuts" }),
    ).toBeNull();
    await expect(
      within(sheet).getByRole("button", { name: "Models" }),
    ).toBeVisible();
  },
};

export const Revealing: Story = {
  args: {
    savedIn: {
      folder: FOLDER,
      onReveal: fn(),
      revealing: true,
      error: null,
    },
  },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const sheet = await openSheet(canvasElement);
    await expect(
      within(sheet).getByRole("button", { name: "Revealing…" }),
    ).toBeDisabled();
  },
};

export const RevealError: Story = {
  args: {
    savedIn: {
      folder: FOLDER,
      onReveal: fn(),
      revealing: false,
      error: "This computer couldn't open its file manager.",
    },
  },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const sheet = await openSheet(canvasElement);
    await expect(
      within(sheet).getByText("This computer couldn't open its file manager."),
    ).toBeVisible();
  },
};

export const Moving: Story = {
  args: {
    savedIn: {
      folder: FOLDER,
      onReveal: fn(),
      onMove: fn(),
      revealing: false,
      moving: true,
      error: null,
    },
  },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const sheet = await openSheet(canvasElement);
    await expect(
      within(sheet).getByRole("button", { name: "Moving…" }),
    ).toBeDisabled();
  },
};

export const MoveUnconfirmed: Story = {
  args: {
    savedIn: {
      folder: FOLDER,
      revealing: false,
      error: null,
      unconfirmed: {
        chosenFolder: "/Volumes/Archive/Podcasts",
        onReloadAndCheck: fn(),
      },
    },
  },
  play: async ({ args, canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const sheet = await openSheet(canvasElement);
    await expect(
      within(sheet).queryByRole("button", { name: "Move…" }),
    ).toBeNull();
    await expect(
      within(sheet).getByText(/The move may have finished/),
    ).toBeVisible();
    await userEvent.click(
      within(sheet).getByRole("button", { name: "Reload and check" }),
    );
    await expect(
      args.savedIn?.unconfirmed?.onReloadAndCheck,
    ).toHaveBeenCalledOnce();
  },
};

export const MoveRefused: Story = {
  args: {
    savedIn: {
      folder: FOLDER,
      onReveal: fn(),
      onMove: fn(),
      revealing: false,
      error:
        "Some edits are still waiting to be saved. Wait for them to send, or restart the app if they stay stuck, then move the episode.",
    },
  },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const sheet = await openSheet(canvasElement);
    await expect(
      within(sheet).getByText(
        "Some edits are still waiting to be saved. Wait for them to send, or restart the app if they stay stuck, then move the episode.",
      ),
    ).toBeVisible();
  },
};

export const JoinFadeLimitPhone: Story = {
  args: { phone: true },
  globals: { viewport: { value: "mobile360", isRotated: false } },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const sheet = await openSheet(canvasElement);
    await expect(
      within(sheet).getByRole("spinbutton", {
        name: "Longest automatic join fade",
      }),
    ).toBeVisible();
  },
};

export const Phone: Story = {
  args: { phone: true },
  globals: { viewport: { value: "mobile360", isRotated: false } },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const sheet = await openSheet(canvasElement);
    await expect(
      within(sheet).getByRole("button", { name: "Commands and shortcuts" }),
    ).toBeVisible();
  },
};

const waitingAssistants = (waiting: number) => ({
  applying: false,
  onChange: fn(),
  saving: false,
  error: null,
  waiting,
  onShowWaiting: fn(),
  lastChanged: null,
});

export const AssistantsWaiting: Story = {
  args: { agentReview: waitingAssistants(0) },
  play: async ({ args, canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const sheet = await openSheet(canvasElement);
    const toggle = within(sheet).getByRole("switch", {
      name: "Let AI assistants apply edits without asking",
    });
    await expect(toggle).not.toBeChecked();
    await expect(toggle).toHaveAccessibleDescription(
      /wait in the Review Queue/,
    );
    await userEvent.click(toggle);
    await expect(args.agentReview?.onChange).toHaveBeenCalledWith(true);
  },
};

export const AssistantsApplyWithWaiting: Story = {
  args: {
    agentReview: {
      ...waitingAssistants(3),
      applying: true,
      lastChanged: "Last changed from the command line, 2:02 PM.",
    },
  },
  play: async ({ args, canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const sheet = await openSheet(canvasElement);
    await expect(
      within(sheet).getByRole("switch", {
        name: "Let AI assistants apply edits without asking",
      }),
    ).toBeChecked();
    await expect(
      within(sheet).getByText(
        "3 edits from assistants are waiting for your review.",
      ),
    ).toBeVisible();
    await userEvent.click(
      within(sheet).getByRole("button", { name: "Open Review Queue" }),
    );
    await expect(args.agentReview?.onShowWaiting).toHaveBeenCalledOnce();
  },
};

export const AssistantsChangedOutsideShareCut: Story = {
  args: {
    agentReview: {
      ...waitingAssistants(0),
      applying: true,
      lastChanged: "Last changed outside ShareCut.",
    },
  },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const sheet = await openSheet(canvasElement);
    await expect(
      within(sheet).getByText("Last changed outside ShareCut."),
    ).toBeVisible();
  },
};

export const AssistantsSaving: Story = {
  args: { agentReview: { ...waitingAssistants(0), saving: true } },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const sheet = await openSheet(canvasElement);
    await expect(
      within(sheet).getByRole("switch", {
        name: "Let AI assistants apply edits without asking",
      }),
    ).toBeDisabled();
  },
};

export const AssistantsRefused: Story = {
  args: {
    agentReview: {
      ...waitingAssistants(0),
      error: "Only the host person changes this.",
    },
  },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const sheet = await openSheet(canvasElement);
    await expect(
      within(sheet).getByText("Only the host person changes this."),
    ).toBeVisible();
  },
};

export const AssistantsPhone: Story = {
  args: { phone: true, agentReview: waitingAssistants(2) },
  globals: { viewport: { value: "mobile360", isRotated: false } },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const sheet = await openSheet(canvasElement);
    await expect(
      within(sheet).getByRole("switch", {
        name: "Let AI assistants apply edits without asking",
      }),
    ).toBeVisible();
  },
};
