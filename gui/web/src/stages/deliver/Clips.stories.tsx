import type { Meta, StoryObj } from "@storybook/react-vite";
import { useState } from "react";
import { fn, screen, userEvent, within } from "storybook/test";
import { viewportStoryParameters } from "../../storybook/storyLayout";
import { ClipsRow } from "./ClipsRow";
import { CLIPS, PEAKS, TOTAL, WORDS } from "./deliverFixture";
import {
  approveClip,
  type Clip,
  removeClip,
  trimClip,
  unapproveClip,
} from "./deliverLogic";

function Live(props: React.ComponentProps<typeof ClipsRow>) {
  const [clips, setClips] = useState<readonly Clip[]>(props.clips);
  return (
    <ClipsRow
      {...props}
      clips={clips}
      onApprove={(id) => setClips(approveClip(clips, id))}
      onUnapprove={(id) => setClips(unapproveClip(clips, id))}
      onRemove={(id) => setClips(removeClip(clips, id))}
      onTrim={(id, edge, at) =>
        setClips(trimClip(clips, id, edge, at, props.total))
      }
    />
  );
}

const meta: Meta<typeof ClipsRow> = {
  title: "Stages/Deliver/Clips",
  component: ClipsRow,
  tags: ["autodocs"],
  render: (args) => <Live {...args} />,
  args: {
    clips: CLIPS,
    onRetitle: fn(),
    onPlay: fn(),
    onApprove: fn(),
    onRemove: fn(),
    onFind: fn(),
    onTrim: fn(),
    onOpenInEdit: fn(),
    total: TOTAL,
  },
  decorators: [
    (Story) => (
      <div style={{ padding: "var(--space-5)", maxInlineSize: "40rem" }}>
        <Story />
      </div>
    ),
  ],
  parameters: {
    ...viewportStoryParameters,
    docs: {
      ...viewportStoryParameters.docs,
      description: {
        component:
          "Clip ideas as cards: play, a title edited in place, the length, one to three strength bars and Use clip. Used clips export with the episode and show up as files next to it. Trim opens a waveform strip with In and Out handles, and the In and Out fields. Dragging a handle snaps to word starts and ends when the host passes words; hold Alt to move freely. Left and Right move a focused handle 10 ms, Shift 100 ms.\n\n**Motion.** Animations come later: marking a clip used fills the card border with `--motion-hover`.",
      },
    },
  },
};

export default meta;
type Story = StoryObj<typeof ClipsRow>;

export const Suggested: Story = {
  play: async ({ canvasElement }) => {
    const view = within(canvasElement);
    await userEvent.click(
      view.getAllByRole("button", { name: /^Use clip / })[0] as HTMLElement,
    );
    await userEvent.click(
      view.getByRole("button", { name: "More for The boat was still there" }),
    );
    await userEvent.click(
      await screen.findByRole("menuitem", { name: "Remove" }),
    );
  },
};

export const Trimming: Story = {
  args: { trimming: "k1" },
  play: async ({ canvasElement }) => {
    await userEvent.click(
      within(canvasElement).getByRole("spinbutton", {
        name: "Out of Nobody asked the river",
      }),
    );
    await userEvent.keyboard("{Control>}a{/Control}650{Enter}");
  },
};

export const TrimmingWithWords: Story = {
  args: { trimming: "k1", words: WORDS, peaks: PEAKS },
  play: async ({ canvasElement }) => {
    within(canvasElement)
      .getByRole("slider", { name: "In handle of Nobody asked the river" })
      .focus();
    await userEvent.keyboard("{Shift>}{ArrowRight}{/Shift}");
  },
};

export const TrimmingNoWords: Story = {
  args: { trimming: "k1", peaks: PEAKS },
  play: async ({ canvasElement }) => {
    within(canvasElement)
      .getByRole("slider", { name: "Out handle of Nobody asked the river" })
      .focus();
    await userEvent.keyboard("{ArrowLeft}");
  },
};

export const TrimmingNoData: Story = {
  args: { trimming: "k1" },
};

export const TrimmingPhone: Story = {
  args: { trimming: "k1", words: WORDS, peaks: PEAKS },
  decorators: [
    (Story) => (
      <div style={{ inlineSize: "22.5rem", maxInlineSize: "100%" }}>
        <Story />
      </div>
    ),
  ],
};

export const TrimmingDark: Story = {
  args: { trimming: "k1", words: WORDS, peaks: PEAKS },
  globals: { theme: "dark" },
};

export const Used: Story = {
  args: { clips: CLIPS.map((clip) => ({ ...clip, approved: true })) },
};

export const UnuseClip: Story = {
  args: { clips: CLIPS.map((clip) => ({ ...clip, approved: true })) },
  play: async ({ canvasElement }) => {
    const view = within(canvasElement);
    await userEvent.click(
      view.getAllByRole("button", { name: /^Don't use / })[0] as HTMLElement,
    );
  },
};

export const OpenInEdit: Story = {
  play: async ({ canvasElement }) => {
    await userEvent.click(
      within(canvasElement).getByRole("button", { name: "More for Cold open" }),
    );
    await userEvent.click(
      await screen.findByRole("menuitem", { name: "Open in Edit" }),
    );
  },
};

export const Empty: Story = {
  args: { clips: [] },
};

export const Loading: Story = { args: { state: "loading" } };

export const Phone: Story = {
  decorators: [
    (Story) => (
      <div style={{ inlineSize: "22.5rem", maxInlineSize: "100%" }}>
        <Story />
      </div>
    ),
  ],
};
