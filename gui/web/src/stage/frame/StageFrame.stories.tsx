import type { Meta, StoryObj } from "@storybook/react-vite";
import type { ReactNode } from "react";
import { userEvent, within } from "storybook/test";
import { HostRoomProvider } from "../../record/hostRoomContext";
import { useHostRoom } from "../../record/useHostRoom";
import {
  portaledOverlayParameters,
  studioViewports,
  viewportStoryParameters,
} from "../../storybook/storyLayout";
import { episode } from "../../test/episodeFixture";
import { recordSnapshot } from "../../test/fixtures";
import { episodeBeforeEach, withEpisode } from "../../test/withEpisode";
import { StageFrame } from "./StageFrame";

const meta: Meta<typeof StageFrame> = {
  title: "Stages/Edit/Frame",
  component: StageFrame,
  beforeEach: episodeBeforeEach,
  args: {
    children: () => (
      <div style={{ padding: "var(--space-5)" }}>The stage host goes here.</div>
    ),
  },
  decorators: [
    withEpisode,
    (Story) => (
      <div data-daw-app-chrome>
        <Story />
      </div>
    ),
  ],
  parameters: {
    ...viewportStoryParameters,
    ...portaledOverlayParameters,
    viewport: { options: studioViewports },
    episode: {},
    docs: {
      description: {
        component:
          "The app-wired frame: header, banners, the stage body slot, the Player and, on a phone, the tab bar. The stage hosts slot in as children; this frame mounts nothing else of the editor.",
      },
    },
  },
  globals: { viewport: { value: "desktop", isRotated: false } },
};

export default meta;
type Story = StoryObj<typeof StageFrame>;

/** What `DawApp` mounts above the frame: the host room the Record badge reads. */
function HostRoomHarness({ children }: { children: ReactNode }) {
  const room = useHostRoom({}, { hydrate: false });
  return <HostRoomProvider value={room}>{children}</HostRoomProvider>;
}
const phone = {
  globals: { viewport: { value: "mobile360", isRotated: false } },
} as const;

const stageTabs = (canvasElement: HTMLElement) => {
  const tablist = within(canvasElement).getAllByRole("tablist", {
    name: "Stages",
  })[0];
  if (!tablist) throw new Error("Expected Stages tablist");
  return tablist;
};

export const Desktop: Story = {};

export const Tablet: Story = {
  globals: { viewport: { value: "tablet", isRotated: false } },
};

export const SwitchStage: Story = {
  play: async ({ canvasElement }) => {
    await userEvent.click(
      await within(stageTabs(canvasElement)).findByRole("tab", {
        name: /Review/,
      }),
    );
  },
};

export const PhoneTabs: Story = {
  ...phone,
};

export const PhoneGuestViewer: Story = {
  ...phone,
  args: { guestShare: true },
  parameters: { episode: { role: "viewer", state: { stage: "review" } } },
};

export const Loading: Story = {
  parameters: { episode: { state: { project: null } } },
};

export const Empty: Story = {
  parameters: {
    episode: {
      project: episode({
        tracks: [],
        clips: { tracks: {}, clip_count: 0 },
        timeline_duration_sec: 0,
        transcript: { utterances: [] },
      }),
    },
  },
};

export const RecordNoPlayer: Story = {
  parameters: { episode: { state: { stage: "record" } } },
};

export const RecordingLive: Story = {
  decorators: [
    (Story) => (
      <HostRoomHarness>
        <Story />
      </HostRoomHarness>
    ),
  ],
  parameters: {
    episode: {
      state: { stage: "edit" },
      record: recordSnapshot({ state: "recording", recording_ms: 70_000 }),
    },
  },
};

export const GuestEditor: Story = {
  args: { guestShare: true },
  parameters: { episode: { role: "editor" } },
};

export const GuestViewer: Story = {
  args: { guestShare: true },
  parameters: { episode: { role: "viewer", state: { stage: "review" } } },
};
