import type { Meta, StoryObj } from "@storybook/react-vite";
import { fn, userEvent, within } from "storybook/test";
import { viewportStoryParameters } from "../storybook/storyLayout";
import { SaveIndicator } from "./SaveIndicator";

const meta: Meta<typeof SaveIndicator> = {
  title: "System/SaveIndicator",
  component: SaveIndicator,
  tags: ["autodocs"],
  args: { state: "saved", onDownload: fn() },
  decorators: [
    (Story) => (
      <div style={{ padding: "var(--space-5)" }}>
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
          'A small light after the title that opens a popover saying the state in words. Saved is a quiet check for anyone who can edit (a Viewer or Commenter sees nothing while saved). Saving is a hollow ring, Waiting an amber slashed cloud with a count, Away the same cloud with "Can\'t reach the host" or "You\'re offline" (an open page whose host or device stopped answering; "This page keeps trying."), Unreachable a hollow amber cloud with "Saved copy" (a guest reading the cached copy because the host cannot be reached), Unkept the same cloud with "Not kept on this device" (a guest browser that blocks or has no room for the saved copy), Failed a red octagon. The popover holds Retry only where it retries, otherwise Open Needs attention, and Download a copy of the project file for the host. One visually hidden status speaks the state; the popover has no live text.\n\n**Motion.** The check fades out after 2 s with `--motion-state` in the animation pass; the 2 s hold is the caller\'s.',
      },
    },
  },
};

export default meta;
type Story = StoryObj<typeof SaveIndicator>;

const light = (canvasElement: HTMLElement) =>
  within(canvasElement).getAllByRole("button")[0] as HTMLElement;

export const Saved: Story = {};
export const JustSaved: Story = {
  args: { justSaved: true },
};
export const Saving: Story = {
  args: { state: "saving" },
};
export const WaitingToSend: Story = {
  args: { state: "offline", waiting: 2 },
};
export const UnkeptBlocked: Story = {
  args: { state: "unkept", storageCause: "blocked" },
};
export const UnkeptFull: Story = {
  args: { state: "unkept", storageCause: "full" },
};
export const AwayHost: Story = {
  args: { state: "away", cause: "host" },
};
export const AwayDevice: Story = {
  args: { state: "away", cause: "device" },
};
export const AwayWithEditsWaiting: Story = {
  args: { state: "away", cause: "host", waiting: 2 },
};
export const Unreachable: Story = {
  args: { state: "unreachable", waiting: 2 },
};
export const UnreachableNothingWaiting: Story = {
  args: { state: "unreachable" },
};
export const Failed: Story = {
  args: {
    state: "failed",
    failure: "unreadable",
    action: { kind: "retry", run: fn() },
  },
};
export const FailedKept: Story = {
  args: {
    state: "failed",
    failure: "unknown",
    kept: true,
    action: { kind: "retry", run: fn() },
  },
};
export const Unavailable: Story = {
  args: {
    state: "failed",
    failure: "project-unavailable",
    reason: "The project file is damaged.",
    action: { kind: "attention", run: fn() },
  },
};
export const PopoverOpen: Story = {
  args: {
    state: "failed",
    failure: "unreadable",
    action: { kind: "retry", run: fn() },
    onDownload: fn(),
  },
  play: async ({ canvasElement }) => {
    await userEvent.click(light(canvasElement));
    const dialog = within(document.body).getByRole("dialog");
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Download a copy" }),
    );
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Retry" }),
    );
  },
};
