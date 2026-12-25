import type { Meta, StoryObj } from "@storybook/react-vite";
import { expect, within } from "storybook/test";
import { groupRows, type RecordSessionSummary } from "../../record";
import {
  studioViewports,
  viewportStoryParameters,
} from "../../storybook/storyLayout";
import { InboxGroup } from "./InboxGroup";
import { CHECKED_AT, LONG_NAME, storedItem } from "./inboxStoryData";

const open = (name: string): RecordSessionSummary => ({
  session_id: "s3",
  number: null,
  planned_number: 3,
  name: null,
  state: "open",
  target_kind: "end",
  takes: [],
  landed: false,
  ended_at: null,
  participants: [
    {
      participant_id: "p_ava",
      display_name: name,
      role: "guest",
      track_id: null,
      recovery_status: "incomplete",
      missing_takes: [0, 1],
      landed_takes: [],
      land_failed_takes: [],
      conflict_reason: null,
      recovery_link: null,
      inbox: [
        storedItem({ envelope_id: "a", take_index: 0, session_id: "s3" }),
        storedItem({ envelope_id: "b", take_index: 1, session_id: "s3" }),
      ],
    },
  ],
});

const OTHER = [
  storedItem({
    envelope_id: "c",
    state: "needs_attention",
    reason: "unmatched",
    kind: null,
    take_index: null,
    session_id: null,
  }),
];

const meta: Meta<typeof InboxGroup> = {
  title: "Stages/Record/Temporary storage",
  component: InboxGroup,
  tags: ["autodocs"],
  parameters: {
    ...viewportStoryParameters,
    viewport: { options: studioViewports },
    docs: {
      description: {
        component:
          "Recordings in temporary storage that no ended session's card carries: people of an open room, and what no listed person matches. It has no buttons. Nothing is drawn without a row.\n\n**Motion.** None.",
      },
    },
  },
  args: {
    rows: groupRows([open("Ava Lindgren")], OTHER, Date.now()),
    checkedAt: CHECKED_AT,
  },
};

export default meta;
type Story = StoryObj<typeof InboxGroup>;

export const Default: Story = {
  play: async ({ canvasElement }) => {
    const group = within(canvasElement).getByRole("region", {
      name: "Recordings in temporary storage",
    });
    await expect(within(group).queryByRole("button")).toBeNull();
    await expect(within(group).getAllByRole("listitem")).toHaveLength(2);
  },
};

export const LongName: Story = {
  args: { rows: groupRows([open(LONG_NAME)], OTHER, Date.now()) },
};

export const Phone: Story = {
  ...LongName,
  globals: { viewport: { value: "mobile360", isRotated: false } },
};
