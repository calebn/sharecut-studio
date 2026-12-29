import type { Meta, StoryObj } from "@storybook/react-vite";
import { fn, userEvent, within } from "storybook/test";
import { viewportStoryParameters } from "../storybook/storyLayout";
import { RoomAlert } from "./RoomAlert";
import {
  LIVE_NO_LINK_KEYS_COPY,
  type RoomAlertInput,
  type RoomAlertKind,
} from "./roomAlertModel";

const meta: Meta<typeof RoomAlert> = {
  title: "Stages/Record/RoomAlert",
  component: RoomAlert,
  tags: ["autodocs"],
  args: { alerts: [] },
  decorators: [
    (Story) => (
      <div
        style={{
          padding: "var(--space-5)",
          maxInlineSize: "22.5rem",
        }}
      >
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
          'The record alert slot: one 44 px Status row under the header with a 20 px glyph, one sentence and one action (saving failed may add Save a copy; room tone adds Skip). The most urgent alert shows (mic lost, no audio, storage failed, saving failed, a notice, recovery, host offline, monitor failed, room tone for a late joiner, clipping, muted, connecting, generic). A "+N" chip opens the rest as Status rows. With no alert the live region stays mounted and empty, so the slot takes no height.\n\n**Motion.** None. Alerts appear and change without animation.',
      },
    },
  },
};

export default meta;
type Story = StoryObj<typeof RoomAlert>;

const ONE = (kind: RoomAlertKind, rest: Partial<RoomAlertInput> = {}) => ({
  alerts: [{ kind, onAction: fn(), ...rest }],
});

export const MicLost: Story = {
  args: ONE("mic-lost"),
};

export const NoAudio: Story = {
  args: ONE("no-audio"),
};

export const StorageFailed: Story = {
  args: ONE("storage-failed"),
};

export const SavingFailed: Story = {
  args: ONE("saving-failed"),
};

export const SavingFailedWithCopy: Story = {
  args: ONE("saving-failed", { onSecondaryAction: fn() }),
};

export const VideoStopped: Story = {
  args: ONE("video-stopped", {
    message:
      "Your video stopped recording, because this computer is almost out of space. Your audio isn't affected. Free up some space, then pause and resume to record your camera again.",
  }),
};

export const Recovery: Story = {
  args: ONE("recovery"),
};

export const ConnectionLost: Story = {
  args: ONE("connection-lost"),
};

export const HostOffline: Story = {
  args: ONE("host-offline", { name: "Rosa" }),
};

export const MonitorFailed: Story = {
  args: ONE("monitor-failed"),
};

export const LiveLocked: Story = {
  args: ONE("live-locked", { message: LIVE_NO_LINK_KEYS_COPY }),
};

export const RoomTone: Story = {
  args: ONE("room-tone", { onSecondaryAction: fn() }),
};

export const RoomToneCapturing: Story = {
  args: ONE("room-tone-capturing", {
    message: "Stay quiet · 0:42",
    progress: 0.3,
    onSecondaryAction: fn(),
  }),
};

export const Clipping: Story = {
  args: { alerts: [{ kind: "clipping" }] },
};

export const Muted: Story = {
  args: { alerts: [{ kind: "muted" }] },
};

export const Connecting: Story = {
  args: ONE("connecting"),
};

export const Generic: Story = {
  args: ONE("generic", {
    message: "The room closed while you were recording.",
  }),
};

export const Notice: Story = {
  args: ONE("notice", {
    message:
      "Recovered 1 partial segment. Download your full-quality recording to keep a copy.",
    onAction: undefined,
  }),
};

export const Empty: Story = {
  args: { alerts: [] },
};

const STACK = [
  { kind: "clipping" as const },
  {
    kind: "generic" as const,
    message: "The room closed while you were recording.",
  },
  { kind: "no-audio" as const, onAction: fn() },
  { kind: "mic-lost" as const, onAction: fn() },
];

export const Stacked: Story = {
  args: { alerts: STACK },
  play: async ({ canvasElement }) => {
    await userEvent.click(
      within(canvasElement).getByRole("button", { name: "3 more alerts" }),
    );
  },
};

export const PhoneWidth: Story = {
  globals: { viewport: { value: "mobile360", isRotated: false } },
  // The default decorator caps the width at 22.5rem, which would hide the 360 container.
  decorators: [],
  render: () => (
    <div
      style={{
        inlineSize: "22.5rem",
        maxInlineSize: "100%",
        paddingInline: "var(--space-5)",
        boxSizing: "border-box",
      }}
    >
      <RoomAlert
        alerts={[
          {
            kind: "generic",
            message:
              "The room closed while you were recording, so the take was kept on this device.",
            onAction: fn(),
          },
        ]}
      />
    </div>
  ),
};

export const DarkPhone: Story = {
  ...PhoneWidth,
  globals: {
    theme: "dark",
    viewport: { value: "mobile360", isRotated: false },
  },
};
