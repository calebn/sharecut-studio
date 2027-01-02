import type { Meta, StoryObj } from "@storybook/react-vite";
import { type ComponentProps } from "react";
import { fn, userEvent, within } from "storybook/test";
import { isolatedStoryParameters } from "../storybook/storyLayout";
import { DialogLauncher } from "../test/DialogLauncher";
import { openDialogByLauncher, useArgState } from "../test/storyDialog";
import { SettingsSheet } from "./SettingsSheet";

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

const openSheet = (canvasElement: HTMLElement) =>
  openDialogByLauncher(canvasElement, {
    launcherName: "Open settings",
    dialogName: "Settings",
  });

export const InProject: Story = {
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const sheet = await openSheet(canvasElement);

    await userEvent.click(within(sheet).getByRole("radio", { name: "Dark" }));

    await userEvent.click(
      within(sheet).getByRole("button", { name: "Reveal in folder" }),
    );

    await userEvent.click(
      within(sheet).getByRole("button", { name: "Models" }),
    );

    await userEvent.click(
      within(sheet).getByRole("button", { name: "Segment library" }),
    );

    await userEvent.click(
      within(sheet).getByRole("button", { name: "Commands and shortcuts" }),
    );
  },
};

export const Browser: Story = {
  args: {
    savedIn: { folder: FOLDER, revealing: false, error: null },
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
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const sheet = await openSheet(canvasElement);

    await userEvent.click(
      within(sheet).getByRole("button", {
        name: "Reset Longest automatic join fade to 40 ms",
      }),
    );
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
};

export const Home: Story = {
  args: {
    savedIn: undefined,
    joinFadeLimit: undefined,
    onOpenShortcuts: undefined,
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
};

export const JoinFadeLimitPhone: Story = {
  args: { phone: true },
  globals: { viewport: { value: "mobile360", isRotated: false } },
};

export const Phone: Story = {
  args: { phone: true },
  globals: { viewport: { value: "mobile360", isRotated: false } },
};

const waitingAssistants = (waiting: number) => ({
  reviewing: false,
  onChange: fn(),
  saving: false,
  error: null,
  waiting,
  onShowWaiting: fn(),
  lastChanged: null,
});

export const AssistantsReviewOff: Story = {
  args: { agentReview: waitingAssistants(0) },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const sheet = await openSheet(canvasElement);
    const toggle = within(sheet).getByRole("switch", {
      name: "Review AI assistants' edits before they apply",
    });

    await userEvent.click(toggle);
  },
};

export const AssistantsReviewOnWithWaiting: Story = {
  args: {
    agentReview: {
      ...waitingAssistants(3),
      reviewing: true,
      lastChanged: "Last changed from the command line, 2:02 PM.",
    },
  },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const sheet = await openSheet(canvasElement);

    await userEvent.click(
      within(sheet).getByRole("button", { name: "Open Review Queue" }),
    );
  },
};

export const AssistantsChangedOutsideShareCut: Story = {
  args: {
    agentReview: {
      ...waitingAssistants(0),
      reviewing: true,
      lastChanged: "Last changed outside ShareCut.",
    },
  },
};

export const AssistantsSaving: Story = {
  args: { agentReview: { ...waitingAssistants(0), saving: true } },
};

export const AssistantsRefused: Story = {
  args: {
    agentReview: {
      ...waitingAssistants(0),
      error: "Only the host person changes this.",
    },
  },
};

export const AssistantsPhone: Story = {
  args: { phone: true, agentReview: waitingAssistants(2) },
  globals: { viewport: { value: "mobile360", isRotated: false } },
};
