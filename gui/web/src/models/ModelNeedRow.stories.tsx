import type { Meta, StoryObj } from "@storybook/react-vite";
import { fn } from "storybook/test";
import { viewportStoryParameters } from "../storybook/storyLayout";
import { UNSUPPORTED_SENTENCE } from "../test/unsupportedStatus";
import { ModelNeedRowView } from "./ModelNeedRow";

const WHISPER = {
  id: "whisper",
  variant: "large-v3-turbo",
  label: "Whisper speech model",
  size: "~1.6 GB",
};

const meta: Meta<typeof ModelNeedRowView> = {
  title: "System/ModelNeedRow",
  component: ModelNeedRowView,
  tags: ["autodocs"],
  args: {
    placement: "need",
    model: WHISPER,
    state: { kind: "missing" },
    onGet: fn(),
    onCancel: fn(),
  },
  decorators: [
    (Story) => (
      <div style={{ padding: "var(--space-5)", maxInlineSize: "26.25rem" }}>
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
          "The in-place answer to a step that needs a model: capability, size, Get, a progress bar with Cancel, and Manage for the Models sheet. It sits inside a Job row or a Check row and is never a modal. In the Models sheet the same row is the 64 px list row: icon, capability, 'Not installed · 360 MB', and Get, a progress bar with a labelled Cancel button, or a More menu with Update and Remove for an out-of-date model and Remove for an installed model. The step resumes by itself when the download lands (`useModelResume`).",
      },
    },
  },
};

export default meta;
type Story = StoryObj<typeof ModelNeedRowView>;

export const Needs: Story = {
  args: { onManage: fn() },
};

export const Downloading: Story = {
  args: {
    state: { kind: "downloading", bytes: 420_000_000, total: 1_600_000_000 },
  },
};

export const Failed: Story = {
  args: {
    state: {
      kind: "failed",
      failure: {
        kind: "network",
        plain: "Couldn't reach the download server.",
      },
    },
    onManage: fn(),
  },
};

export const ListMissing: Story = {
  args: { placement: "list", model: { ...WHISPER, size: "~360 MB" } },
};

export const ListInstalled: Story = {
  args: { placement: "list", state: { kind: "installed" } },
};

export const ListDownloading: Story = {
  args: {
    placement: "list",
    state: { kind: "downloading", bytes: 420_000_000, total: 1_600_000_000 },
  },
};

const UNSUPPORTED = {
  kind: "unsupported",
  hint: UNSUPPORTED_SENTENCE,
} as const;

export const Unsupported: Story = {
  args: { state: UNSUPPORTED },
};

export const ListUnsupported: Story = {
  args: { placement: "list", state: UNSUPPORTED },
};
