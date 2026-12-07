import type { Meta, StoryObj } from "@storybook/react-vite";
import { expect, fn, userEvent, within } from "storybook/test";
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

export const Saved: Story = {
  play: async ({ canvasElement }) => {
    await expect(light(canvasElement)).toHaveAccessibleName("Saved");
    await expect(light(canvasElement).querySelector("svg")).not.toBeNull();
    await expect(within(canvasElement).getByRole("status")).toHaveTextContent(
      "Saved",
    );
  },
};
export const JustSaved: Story = {
  args: { justSaved: true },
  play: async ({ canvasElement }) => {
    await expect(canvasElement.querySelector(".sys-save--just")).not.toBeNull();
  },
};
export const Saving: Story = {
  args: { state: "saving" },
  play: async ({ canvasElement }) => {
    await expect(light(canvasElement)).toHaveAccessibleName("Saving");
  },
};
export const WaitingToSend: Story = {
  args: { state: "offline", waiting: 2 },
  play: async ({ canvasElement }) => {
    await expect(light(canvasElement)).toHaveAccessibleName(
      "Not saved yet, 2 waiting to send",
    );
  },
};
export const UnkeptBlocked: Story = {
  args: { state: "unkept", storageCause: "blocked" },
  play: async ({ canvasElement }) => {
    await expect(light(canvasElement)).toHaveTextContent(
      "Not kept on this device",
    );
    await expect(within(canvasElement).queryByRole("alert")).toBeNull();
  },
};
export const UnkeptFull: Story = {
  args: { state: "unkept", storageCause: "full" },
  play: async ({ canvasElement }) => {
    await expect(light(canvasElement)).toHaveTextContent(
      "Not kept on this device",
    );
    await expect(within(canvasElement).queryByRole("alert")).toBeNull();
  },
};
export const AwayHost: Story = {
  args: { state: "away", cause: "host" },
  play: async ({ canvasElement }) => {
    await expect(light(canvasElement)).toHaveTextContent(
      "Can't reach the host",
    );
    await expect(within(canvasElement).getByRole("status")).toHaveTextContent(
      "Can't reach the host. This page keeps trying.",
    );
  },
};
export const AwayDevice: Story = {
  args: { state: "away", cause: "device" },
  play: async ({ canvasElement }) => {
    await expect(light(canvasElement)).toHaveTextContent("You're offline");
  },
};
export const AwayWithEditsWaiting: Story = {
  args: { state: "away", cause: "host", waiting: 2 },
  play: async ({ canvasElement }) => {
    await expect(light(canvasElement)).toHaveTextContent(
      "Can't reach the host · 2 waiting",
    );
  },
};
export const AwayCompact: Story = {
  args: { state: "away", cause: "device", compact: true, waiting: 2 },
  play: async ({ canvasElement }) => {
    await expect(canvasElement.querySelector(".sys-save")).toHaveClass(
      "sys-save--compact",
    );
  },
};
export const Unreachable: Story = {
  args: { state: "unreachable", waiting: 2 },
  play: async ({ canvasElement }) => {
    await expect(light(canvasElement)).toHaveTextContent(
      "Saved copy · 2 waiting",
    );
    await expect(within(canvasElement).getByRole("status")).toHaveTextContent(
      "It is read-only.",
    );
  },
};
export const UnreachableNothingWaiting: Story = {
  args: { state: "unreachable" },
  play: async ({ canvasElement }) => {
    await expect(light(canvasElement)).toHaveTextContent("Saved copy");
    await expect(light(canvasElement)).not.toHaveTextContent("waiting");
  },
};
export const UnreachableCompact: Story = {
  args: { state: "unreachable", compact: true, waiting: 2 },
  play: async ({ canvasElement }) => {
    await expect(canvasElement.querySelector(".sys-save")).toHaveClass(
      "sys-save--compact",
    );
  },
};
export const Failed: Story = {
  args: {
    state: "failed",
    failure: "unreadable",
    action: { kind: "retry", run: fn() },
  },
  play: async ({ canvasElement }) => {
    await expect(light(canvasElement)).toHaveAccessibleName("Save failed");
    await expect(within(canvasElement).queryByRole("alert")).toBeNull();
    await expect(
      within(canvasElement).queryByRole("button", { name: /Retry|Download/ }),
    ).toBeNull();
  },
};
export const FailedKept: Story = {
  args: {
    state: "failed",
    failure: "unknown",
    kept: true,
    action: { kind: "retry", run: fn() },
  },
  play: async ({ canvasElement }) => {
    await expect(within(canvasElement).getByRole("status")).toHaveTextContent(
      "Your change is kept. Retry sends it again.",
    );
  },
};
export const FailedCompact: Story = {
  args: { state: "failed", failure: "unreadable", compact: true },
  play: async ({ canvasElement }) => {
    await expect(canvasElement.querySelector(".sys-save")).toHaveClass(
      "sys-save--compact",
    );
  },
};
export const Unavailable: Story = {
  args: {
    state: "failed",
    failure: "project-unavailable",
    reason: "The project file is damaged.",
    action: { kind: "attention", run: fn() },
  },
  play: async ({ canvasElement }) => {
    await expect(light(canvasElement)).toHaveAccessibleName(
      "Project can't be saved",
    );
  },
};
export const PopoverOpen: Story = {
  args: {
    state: "failed",
    failure: "unreadable",
    action: { kind: "retry", run: fn() },
    onDownload: fn(),
  },
  play: async ({ args, canvasElement }) => {
    await userEvent.click(light(canvasElement));
    const dialog = within(document.body).getByRole("dialog");
    await expect(dialog).toHaveAccessibleName("Save failed");
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Download a copy" }),
    );
    await expect(args.onDownload).toHaveBeenCalledOnce();
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Retry" }),
    );
    await expect(args.action?.run).toHaveBeenCalledOnce();
  },
};
