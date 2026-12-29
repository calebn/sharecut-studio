import type { Meta, StoryObj } from "@storybook/react-vite";
import { fn, userEvent, within } from "storybook/test";
import { viewportStoryParameters } from "../../storybook/storyLayout";
import { registryModels, withModels } from "../../test/modelsStory";
import { ROWS } from "./prepareFixture";
import { ReadyList } from "./ReadyList";

const meta: Meta<typeof ReadyList> = {
  title: "Stages/Prepare/ReadyList",
  component: ReadyList,
  tags: ["autodocs"],
  args: { rows: ROWS.running, onAction: fn() },
  decorators: [
    (Story) => (
      <main
        aria-label="Stage"
        style={{
          padding: "var(--space-5)",
          maxInlineSize: "40rem",
          background: "var(--color-bg-canvas)",
        }}
      >
        <Story />
      </main>
    ),
  ],
  parameters: {
    ...viewportStoryParameters,
    docs: {
      ...viewportStoryParameters.docs,
      description: {
        component:
          'The Getting ready rows: Add audio, Transcribe, Line up tracks, Clean and level, Find suggestions, each a Status row in a Status list. A row has one primary action in its line; any other button sits in the row\'s opened body as a labelled group (Hear it, Looks right, Undo move; Keep my fixes, Replace). A row that needs you comes first and starts open, but opening never moves focus, so a step that finishes while someone types does not pull them away. Keep my fixes is the filled default and Replace, which overwrites hand-fixed words, is the outlined danger button. Rows are 48 px at every width. A row that waits on a model holds the Model need row inside it: "Needs the transcription model" and Get, then a progress bar with Cancel.\n\n**Motion.** Bars grow with `--motion-state`; a row opens with `--motion-panel`. Not implemented in this slice.',
      },
    },
  },
};

export default meta;
type Story = StoryObj<typeof ReadyList>;

export const Queued: Story = {
  args: { rows: ROWS.queued },
};

export const Running: Story = {
  args: { rows: ROWS.running },
};

export const NeedsAlignCheck: Story = {
  args: { rows: ROWS.alignCheck },
};

export const NeedsModel: Story = {
  args: { rows: ROWS.needsModel },
  decorators: [withModels],
};

export const ModelDownloading: Story = {
  args: { rows: ROWS.needsModel },
  decorators: [withModels],
  parameters: {
    models: {
      models: registryModels({
        whisper: {
          kind: "downloading",
          bytes: 640_000_000,
          total: 1_600_000_000,
        },
      }),
      busy: true,
    },
  },
};

export const KeepMyFixes: Story = {
  args: { rows: ROWS.keepFixes },
};

export const Failed: Story = {
  args: { rows: ROWS.failed },
  play: async ({ canvasElement }) => {
    await userEvent.click(
      within(canvasElement).getByRole("button", {
        name: "Details for Transcribe",
      }),
    );
  },
};

export const Done: Story = {
  args: { rows: ROWS.done },
};

export const DoneWithDetails: Story = {
  args: {
    rows: [
      {
        id: "clean",
        state: "done",
        title: "Clean and level",
        detail: "Cleaned and levelled both tracks",
        details: "Clean · highpass on 2 dialogue tracks",
      },
    ],
  },
  play: async ({ canvasElement }) => {
    await userEvent.click(
      within(canvasElement).getByRole("button", {
        name: "Details for Clean and level",
      }),
    );
  },
};

export const ApproximateTimingOnPhone: Story = {
  args: { rows: ROWS.approximateTimingPhone },
};

export const ApproximateTiming: Story = {
  args: { rows: ROWS.approximateTiming },
  decorators: [withModels],
};
