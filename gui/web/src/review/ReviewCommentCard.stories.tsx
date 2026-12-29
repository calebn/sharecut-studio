import type { Meta, StoryObj } from "@storybook/react-vite";
import { fn } from "storybook/test";
import { PhoneFrame } from "../storybook/ComposerHarness";
import {
  COMMENT_WITH_ACTIONS,
  RESOLVED_COMMENT,
} from "../storybook/commentFixtures";
import {
  commentCardStoryMeta,
  storyParameters,
} from "../storybook/commentStoryMeta";
import type { CommentCard } from "../system/CommentCard";

const meta = {
  ...commentCardStoryMeta,
  title: "Stages/Review/CommentCard",
  parameters: storyParameters(
    "A Review comment with its thread, in the states the stage meets. The caller owns the Undo toast for Resolve.\n\n**Motion.** Animations come later.",
  ),
} satisfies Meta<typeof CommentCard>;

export default meta;
type Story = StoryObj<typeof CommentCard>;

export const Open: Story = {};

export const WithActions: Story = {
  args: { comment: COMMENT_WITH_ACTIONS },
};

export const Replying: Story = {
  args: {
    comment: COMMENT_WITH_ACTIONS,
    reply: {
      body: "",
      onBodyChange: fn(),
      onSubmit: fn(),
    },
  },
};

export const Resolved: Story = { args: { comment: RESOLVED_COMMENT } };

export const Queued: Story = {
  args: { pending: { state: "queued" } },
};

export const Failed: Story = {
  args: {
    pending: { state: "failed", onRetry: fn(), onRemove: fn() },
  },
};

export const Commenter: Story = {
  args: {
    comment: COMMENT_WITH_ACTIONS,
    onResolve: undefined,
    onToggleAction: undefined,
    reply: { body: "", onBodyChange: fn(), onSubmit: fn() },
  },
};

export const Phone: Story = {
  args: {
    comment: COMMENT_WITH_ACTIONS,
    reply: {
      body: "",
      onBodyChange: fn(),
      onSubmit: fn(),
    },
  },
  decorators: [
    (Story) => (
      <PhoneFrame>
        <Story />
      </PhoneFrame>
    ),
  ],
};
