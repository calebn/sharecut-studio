import type { Meta, StoryObj } from "@storybook/react-vite";
import { fn } from "storybook/test";
import {
  COMMENT_WITH_ACTIONS,
  RESOLVED_COMMENT,
} from "../storybook/commentFixtures";
import {
  commentCardStoryMeta,
  storyParameters,
} from "../storybook/commentStoryMeta";
import type { CommentCard } from "./CommentCard";

const meta = {
  ...commentCardStoryMeta,
  title: "System/CommentCard",
  parameters: storyParameters(
    "A comment as plain data: author, time in mono, body, replies and action items. Select jumps the playhead. Resolve hands the Undo toast to the caller. A callback left out removes its control: with no resolve and no toggles the action items are a plain list, and with no reply the card has no field. An unsent comment shows the queued clock, or Not sent with Try again and Remove when the server refused it. Replying reuses the Composer.\n\n**Motion.** Animations come later: a resolved card settles to its quiet line. A phone queue row swipes right for its verb, which resolves a comment; the card has no swipe of its own.",
  ),
} satisfies Meta<typeof CommentCard>;

export default meta;
type Story = StoryObj<typeof CommentCard>;

export const Open: Story = {};

export const Selected: Story = { args: { selected: true } };

export const WithActions: Story = { args: { comment: COMMENT_WITH_ACTIONS } };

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

export const WaitingWithDontSend: Story = {
  args: { pending: { state: "queued", onDontSend: fn() } },
};

export const Sending: Story = {
  args: { pending: { state: "queued", sending: true, onDontSend: fn() } },
};

export const WaitingReply: Story = {
  args: {
    comment: {
      ...COMMENT_WITH_ACTIONS,
      replies: [
        { id: "r1", author: "Maya", body: "Agreed." },
        { id: "r2", author: "Sam", body: "Fixing it now.", pending: "queued" },
      ],
    },
    onDontSendReply: fn(),
  },
};

export const WithPicture: Story = {
  args: {
    comment: { ...COMMENT_WITH_ACTIONS, at: { start: 83 } },
    pictureUrl: `data:image/svg+xml,${encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 9"><rect width="16" height="9" fill="teal"/></svg>')}`,
  },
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
