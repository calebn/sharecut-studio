import type { Meta, StoryObj } from "@storybook/react-vite";
import { fn, userEvent, within } from "storybook/test";
import { viewportStoryParameters } from "../storybook/storyLayout";
import { HOLD_TO_STOP_MS, RecordButton } from "./RecordButton";

const meta: Meta<typeof RecordButton> = {
  title: "System/RecordButton",
  component: RecordButton,
  tags: ["autodocs"],
  args: { face: "idle", onStart: fn(), onStop: fn() },
  decorators: [
    (Story) => (
      <div
        style={{
          padding: "var(--space-8) var(--space-6) var(--space-6)",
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
        component: `The one control that records, 64 px round. A record-red circle starts a take or resumes a paused one. While live it is a square in a ring: hold it for ${HOLD_TO_STOP_MS} ms and the ring fills, then the take stops. While live, a small "Hold to stop" caption shows under it whenever the take is live and the button is not busy. Letting go early cancels, and the caption turns bold and primary colour for two seconds with a short shake. Keyboard and assistive tech cannot hold, so Enter or Space asks first with Keep recording focused; the button's description says so, and that holding stops with a pointer.\n\n**Motion.** The ring fill is a linear transition over the hold time, only when the system allows motion. The stop is timed in code, so it completes the same with reduced motion. The caption's shake is a short translate bump, only when the system allows motion; reduced-motion users get the colour and weight change without movement. Later: a pulse on the live face.`,
      },
    },
  },
};

export default meta;
type Story = StoryObj<typeof RecordButton>;

export const Idle: Story = {};

export const Live: Story = { args: { face: "live" } };

/** The "Quiet please" countdown: tapping starts the take now. */
export const Countdown: Story = {
  args: { face: "countdown", numeral: 2 },
};

export const CountdownHold: Story = {
  args: { face: "countdown", numeral: null },
};

export const Paused: Story = {
  args: { face: "paused" },
};

export const Holding: Story = {
  args: { face: "live" },
  play: async ({ canvasElement }) => {
    const button = within(canvasElement).getByRole("button", {
      name: "Stop take",
    });
    await userEvent.pointer({ keys: "[MouseLeft>]", target: button });
  },
};

export const ReleasedEarly: Story = {
  args: { face: "live" },
  play: async ({ canvasElement }) => {
    const button = within(canvasElement).getByRole("button", {
      name: "Stop take",
    });
    await userEvent.pointer([
      { keys: "[MouseLeft>]", target: button },
      { keys: "[/MouseLeft]" },
    ]);
  },
};

export const RestingCaption: Story = {
  args: { face: "live" },
};

export const KeyboardConfirm: Story = {
  args: { face: "live" },
  play: async ({ canvasElement }) => {
    within(canvasElement).getByRole("button", { name: "Stop take" }).focus();
    await userEvent.keyboard("{Enter}");
  },
};

export const Busy: Story = {
  args: { face: "idle", busy: true },
};

export const DisabledWithReason: Story = {
  args: {
    face: "idle",
    disabledReason:
      "Your mic is off. Start is available when a guest has accepted.",
  },
};
