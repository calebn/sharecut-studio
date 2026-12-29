import type { Meta, StoryObj } from "@storybook/react-vite";
import { fn, userEvent, waitFor, within } from "storybook/test";
import { personIdentitiesOf } from "../../presence/personNames";
import { viewportStoryParameters } from "../../storybook/storyLayout";
import { sessionClient } from "../../test/fixtures";
import { AvatarStackView } from "./AvatarStackView";
import type { PresenceViewer } from "./personCard";

const SELF = sessionClient({
  client_id: "story-self",
  followers: 2,
  meta: { display_name: "You", color_index: 0 },
});
const ROSA = sessionClient({
  client_id: "rosa",
  access: { kind: "guest", link_role: "commenter" },
  meta: {
    display_name: "Rosa",
    color_index: 1,
    ui: { tab: "impact" },
    transport: { playhead_sec: 1394, playing: false, rate: 1 },
  },
});
const MAYA = sessionClient({
  client_id: "maya",
  meta: {
    display_name: "Maya",
    color_index: 2,
    ui: { tab: "transcript" },
    transport: { playhead_sec: 312, playing: false, rate: 1 },
  },
});
const BO = sessionClient({
  client_id: "bo",
  role: "agent",
  access: { kind: "agent" },
  meta: { display_name: "Bo", color_index: 3, ui: { tab: "pipeline" } },
});
const CY = sessionClient({
  client_id: "cy",
  meta: { display_name: "Cy", color_index: 4, following: "rosa" },
});
const DI = sessionClient({
  client_id: "di",
  meta: { display_name: "Di", color_index: 5 },
});

const PEOPLE = personIdentitiesOf([SELF, ROSA, MAYA, BO, CY, DI]);

const VIEWER: PresenceViewer = {
  stage: "edit",
  durationSec: 3600,
  caps: { guestShare: false, breakpoint: "desktop", role: "host" },
};

const meta: Meta<typeof AvatarStackView> = {
  title: "Stages/Frame/Presence",
  component: AvatarStackView,
  tags: ["autodocs"],
  parameters: {
    ...viewportStoryParameters,
    docs: {
      ...viewportStoryParameters.docs,
      description: {
        component:
          "The header's people. Up to three 24 px faces with a 2 px ring in the person's colour and a 12 px badge for the stage they are in when it is not yours; a count for the rest. A face opens a menu with their name, role and where they are, Follow and Go to where they are (absent when this link cannot open that stage). Following thickens the ring to 3 px and adds a 32 px pill, Following Rosa with a stop button; the phone keeps one face, a count, and the pill's glyph and stop button.",
      },
    },
  },
  decorators: [
    (Story, context) => (
      <div
        className="sys-app-header-host"
        style={{ maxInlineSize: context.parameters.headerWidth ?? "56rem" }}
      >
        <div className="sys-header-right">
          <Story />
        </div>
      </div>
    ),
  ],
  args: {
    self: SELF,
    people: PEOPLE,
    followingClientId: null,
    viewer: VIEWER,
    onFollow: fn(),
    onUnfollow: fn(),
    onGoTo: fn(),
  },
};
export default meta;

type Story = StoryObj<typeof meta>;

export const Solo: Story = {
  args: { others: [], self: undefined },
};

export const Avatars: Story = {
  args: { others: [ROSA, MAYA, BO] },
};

export const Overflow: Story = {
  args: { others: [ROSA, MAYA, BO, CY, DI] },
  play: async ({ canvasElement }) => {
    await userEvent.click(
      within(canvasElement).getByRole("button", { name: "+2 more" }),
    );
  },
};

export const Popover: Story = {
  args: { others: [ROSA, MAYA] },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(
      canvas.getByRole("button", { name: "Rosa, Commenter, Review, 23:14" }),
    );
    const body = within(document.body);
    await body.findByRole("menu", { name: "Rosa, Commenter, Review, 23:14" });
    await userEvent.click(
      body.getByRole("menuitem", { name: "Go to where they are" }),
    );
    await waitFor(() => {
      if (body.queryByRole("menu") !== null) throw new Error("Still open");
    });
    await userEvent.click(
      canvas.getByRole("button", { name: "Rosa, Commenter, Review, 23:14" }),
    );
    await userEvent.click(
      await body.findByRole("menuitem", { name: "Follow" }),
    );
  },
};

export const GuestPopover: Story = {
  args: {
    others: [BO],
    viewer: {
      stage: "review",
      durationSec: 3600,
      caps: { guestShare: true, breakpoint: "desktop", role: "viewer" },
    },
  },
  play: async ({ canvasElement }) => {
    await userEvent.click(
      within(canvasElement).getByRole("button", { name: /^Bo/ }),
    );
  },
};

export const Following: Story = {
  args: { others: [ROSA, MAYA], followingClientId: "rosa" },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);

    await userEvent.click(
      canvas.getByRole("button", { name: "Stop following Rosa" }),
    );
  },
};

export const FollowingPhone: Story = {
  parameters: {
    headerWidth: "22rem",
    viewport: { defaultViewport: "mobile390" },
  },
  args: { others: [ROSA, MAYA, BO], followingClientId: "rosa" },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);

    await userEvent.click(
      canvas.getByRole("button", { name: "Stop following Rosa" }),
    );
  },
};

export const FollowingFolded: Story = {
  parameters: {
    headerWidth: "22rem",
    viewport: { defaultViewport: "mobile390" },
  },
  args: {
    variant: "pill",
    others: [ROSA, MAYA, BO],
    followingClientId: "rosa",
  },
};

export const FollowingFoldedIdle: Story = {
  parameters: { headerWidth: "22rem" },
  args: { variant: "pill", others: [ROSA, MAYA], followingClientId: null },
};

export const PeopleMenu: Story = {
  decorators: [
    (Story) => (
      <div role="menu" aria-label="People" className="ui-menu-panel">
        <Story />
      </div>
    ),
  ],
  args: { variant: "menu", others: [ROSA, MAYA] },
};
