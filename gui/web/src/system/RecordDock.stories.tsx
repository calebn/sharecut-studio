import type { Meta, StoryObj } from "@storybook/react-vite";
import { fn, userEvent, within } from "storybook/test";
import { viewportStoryParameters } from "../storybook/storyLayout";
import { RecordDock } from "./RecordDock";

const meta: Meta<typeof RecordDock> = {
  title: "System/RecordDock",
  component: RecordDock,
  tags: ["autodocs"],
  args: {
    seat: "host",
    record: { face: "idle", onStart: fn(), onStop: fn() },
    onMute: fn(),
    onComment: fn(),
    onPause: fn(),
    onNotes: fn(),
    onMore: fn(),
    onLeave: fn(),
  },
  decorators: [
    (Story) => (
      <div style={{ paddingBlockStart: "12rem", maxInlineSize: "80rem" }}>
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
          "The Record stage's Action bar in its transport form: centred round buttons, 48 px secondaries around one 64 px primary, 16 px apart, with Leave or More 24 px away at the far right, pulled closer under 40rem. The primary is the most frequent act for the role: Record for the host, Mute for a guest, Comment for a producer. Only the buttons a role has are present. After Stop a status line replaces the secondaries. Presentational: state in, callbacks out.\n\n**Motion.** None yet. Later: the Record button pulse and the status line cross-fade.",
      },
    },
  },
};

export default meta;
type Story = StoryObj<typeof RecordDock>;

export const RecordHost: Story = {};

export const RecordHostLive: Story = {
  args: { record: { face: "live", onStart: fn(), onStop: fn() } },
};

export const RecordHostPaused: Story = {
  args: { record: { face: "paused", onStart: fn(), onStop: fn() } },
};

export const RecordHostMicOff: Story = {
  args: {
    record: {
      face: "idle",
      disabledReason:
        "Your mic is off. Start is available when a guest has accepted.",
      onStart: fn(),
      onStop: fn(),
    },
  },
};

export const RecordGuest: Story = {
  args: { seat: "guest", record: undefined },
};

export const RecordGuestMuted: Story = {
  args: { seat: "guest", record: undefined, muted: true, unreadNotes: 2 },
};

export const RecordGuestSaving: Story = {
  args: {
    seat: "guest",
    record: undefined,
    dock: {
      kind: "status",
      text: "Saving · 64% · keep this page open",
      leaveHeld: "Your recording is still saving",
    },
  },
};

export const GuestSaved: Story = {
  args: {
    seat: "guest",
    record: undefined,
    dock: { kind: "done", text: "Saved to project. You can close this page." },
    onDone: fn(),
  },
};

export const GuestLeaveHeld: Story = {
  args: {
    seat: "guest",
    record: undefined,
    dock: { kind: "controls", leaveHeld: "You can leave after this take." },
  },
  play: async ({ canvasElement }) => {
    await userEvent.click(
      within(canvasElement).getByRole("button", { name: "Leave room" }),
    );
  },
};

export const GuestLeaveAfterHostGone: Story = {
  args: {
    seat: "guest",
    record: undefined,
    dock: {
      kind: "controls",
      leaveWarning:
        "Leaving stops recording on this device. Keep this page open so it can reach the host.",
    },
  },
};

export const RecordProducer: Story = {
  args: { seat: "producer", record: undefined, notesOpen: true },
};

export const GuestPhoneLabelled: Story = {
  args: { seat: "guest", record: undefined, labelled: true, notes: false },
};

export const ProducerPhoneLabelled: Story = {
  args: { seat: "producer", record: undefined, labelled: true, notes: false },
};

export const HostPhoneLabelled: Story = {
  args: {
    seat: "host",
    labelled: true,
    notes: false,
    showComment: false,
    record: { face: "idle", onStart: fn(), onStop: fn() },
  },
};

export const HostPhoneLabelledPaused: Story = {
  args: {
    seat: "host",
    labelled: true,
    notes: false,
    record: { face: "paused", onStart: fn(), onStop: fn() },
  },
};

export const HostPhoneReasonPrinted: Story = {
  args: {
    seat: "host",
    labelled: true,
    notes: false,
    showComment: false,
    record: {
      face: "idle",
      disabledReason:
        "Your mic is off. Start is available when a guest has accepted.",
      onStart: fn(),
      onStop: fn(),
    },
  },
};
