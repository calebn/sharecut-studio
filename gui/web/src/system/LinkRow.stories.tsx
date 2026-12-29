import type { Meta, StoryObj } from "@storybook/react-vite";
import { fn, userEvent, within } from "storybook/test";
import { largeText } from "../storybook/largeText";
import { viewportStoryParameters } from "../storybook/storyLayout";
import { LinkRow } from "./LinkRow";

const LINK = "https://share.example.app/l/7Hq2mXk9TnP4vLr8Za3w";

const meta: Meta<typeof LinkRow> = {
  title: "System/LinkRow",
  component: LinkRow,
  tags: ["autodocs"],
  args: {
    access: "commenter",
    link: null,
    onCopy: fn(),
  },
  decorators: [
    (Story) => (
      <div style={{ padding: "var(--space-5)", maxInlineSize: "40rem" }}>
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
          "A link and what it allows: role, the link in mono cut in the middle, online-sharing glyph, who opened it with a count, the pin toggle, Copy and More (Allow AI assistants, Replace link, Stop sharing; the QR code is not built yet). There is no Create button; the link is made on first Copy. A blocked clipboard selects the text and the button reads Press ⌘C. On phone Copy becomes Share; when clipboard copy is refused, it reads Select the link, then copy.\n\n**Motion.** Animations come later: Copied holds 2 s and eases back with `--motion-hover`.",
      },
    },
  },
};

export default meta;
type Story = StoryObj<typeof LinkRow>;

export const Fresh: Story = {};

export const Copied: Story = { args: { link: LINK, copyState: "copied" } };

export const ClipboardBlocked: Story = {
  args: { link: LINK, copyState: "blocked" },
};

export const WithViewers: Story = {
  args: {
    link: LINK,
    openedBy: [
      { name: "Rosa", colorIndex: 2 },
      { name: "Jon", colorIndex: 1 },
    ],
  },
};

export const NoMix: Story = { args: { noMix: { onRefresh: fn() } } };

export const ReadyRowLargeText: Story = {
  args: {
    onRole: fn(),
    linkName: "new Commenter link",
    note: "Follows the latest version",
    pin: { pressed: false, onChange: fn() },
    more: [
      {
        id: "mcp",
        label: "Allow AI assistants",
        checked: false,
        onSelect: fn(),
      },
    ],
  },
  beforeEach: largeText,
  decorators: [
    (Story) => (
      <div style={{ inlineSize: "8rem", maxInlineSize: "none" }}>
        <Story />
      </div>
    ),
  ],
};

export const NoAddress: Story = {
  args: {
    access: "viewer",
    linkName: "Viewer link",
    placeholder: "This link has no address to copy yet.",
    disabledReason: "This link has no address to copy yet.",
    note: "Follows the latest version",
    pin: { pressed: false, disabledReason: "Pinned when it was made." },
  },
  decorators: [
    (Story) => (
      <div style={{ inlineSize: "20rem", maxInlineSize: "none" }}>
        <Story />
      </div>
    ),
  ],
};

export const PhoneBlocked: Story = {
  args: { link: LINK, share: true, compact: true, copyState: "blocked" },
  decorators: [
    (Story) => (
      <div style={{ inlineSize: "22.5rem", maxInlineSize: "100%" }}>
        <Story />
      </div>
    ),
  ],
};

export const Phone: Story = {
  args: { link: LINK, share: true, compact: true },
  decorators: [
    (Story) => (
      <div style={{ inlineSize: "22.5rem", maxInlineSize: "100%" }}>
        <Story />
      </div>
    ),
  ],
};

export const RoleChoice: Story = {
  args: { onRole: fn() },
};

export const Pinned: Story = {
  args: {
    access: "viewer",
    link: LINK,
    note: "Pinned to Rough cut",
    pin: { pressed: true, disabledReason: "Pinned when it was made." },
  },
};

export const PinToggle: Story = {
  args: { pin: { pressed: false, onChange: fn() } },
};

export const People: Story = {
  args: {
    link: LINK,
    openedBy: [
      { name: "Rosa", colorIndex: 2 },
      { name: "Jon", colorIndex: 1 },
      { name: "Mei", colorIndex: 3 },
      { name: "Ade", colorIndex: 4 },
    ],
    openedCount: 7,
  },
};

export const More: Story = {
  args: {
    link: LINK,
    linkName: "Commenter link",
    more: [
      {
        id: "mcp",
        label: "Allow AI assistants",
        checked: false,
        onSelect: fn(),
      },
      { id: "stop", label: "Stop sharing", onSelect: fn() },
    ],
  },
  play: async ({ canvasElement }) => {
    await userEvent.click(
      within(canvasElement).getByRole("button", {
        name: "More for Commenter link",
      }),
    );
  },
};

export const OnlineAnywhere: Story = {
  args: { link: LINK, reach: "anywhere" },
  play: async ({ canvasElement }) => {
    await userEvent.click(
      within(canvasElement).getByRole("button", {
        name: "Reachable from anywhere",
      }),
    );
  },
};

export const NetworkOnly: Story = {
  args: { link: LINK, reach: "network" },
  play: async ({ canvasElement }) => {
    await userEvent.click(
      within(canvasElement).getByRole("button", {
        name: "Only on this network",
      }),
    );
  },
};
