import type { Meta, StoryObj } from "@storybook/react-vite";
import { within } from "storybook/test";
import { TrackColumn } from "../stage/edit/TrackColumn";
import { viewportStoryParameters } from "../storybook/storyLayout";
import { selections } from "../test/episodeFixture";
import {
  RECORDED_SESSIONS_RESPONSE,
  recordedSessionsProject,
} from "../test/sessionBandsFixture";
import { episodeBeforeEach, withEpisode } from "../test/withEpisode";
import { TimelineView } from "./TimelineView";

const meta: Meta<typeof TimelineView> = {
  title: "Templates/Timeline",
  component: TimelineView,
  beforeEach: episodeBeforeEach,
  decorators: [
    withEpisode,
    (Story, context) => (
      <div
        className={`stage-frame stage-frame--${context.parameters.framePhone ? "phone" : "desktop"}`}
        style={{
          blockSize: "24rem",
          gridTemplateRows: "minmax(0, 1fr)",
          inlineSize: context.parameters.framePhone ? "360px" : undefined,
        }}
      >
        <main className="stage-frame-body">
          <div className="edit-workspace">
            <div className="edit-timeline-col">
              <div className="edit-timeline-main">
                <Story />
              </div>
            </div>
          </div>
        </main>
      </div>
    ),
  ],
  parameters: { ...viewportStoryParameters, episode: {} },
  args: {
    headerSlot: <TrackColumn showSoloChip />,
  },
};

export default meta;
type Story = StoryObj<typeof TimelineView>;

export const Arranged: Story = {
  play: async ({ canvasElement }) => {
    await within(canvasElement).findByRole("button", { name: "Mira" });
  },
};

export const ClipSelected: Story = {
  parameters: { episode: { selection: selections.clip } },
  play: async ({ canvasElement }) => {
    await within(canvasElement).findByRole("button", { name: "Mira" });
  },
};

export const Loading: Story = {
  parameters: { episode: { state: { project: null } } },
};

export const PhoneFixedPlayhead: Story = {
  args: { fixedPlayhead: true, headerSlot: undefined },
  parameters: { framePhone: true },
};

const recordedEpisode = { project: recordedSessionsProject() };

export const WithRecordedSessions: Story = {
  parameters: {
    episode: {
      ...recordedEpisode,
      responses: { "/api/record/sessions": RECORDED_SESSIONS_RESPONSE },
    },
  },
  play: async ({ canvasElement }) => {
    await within(canvasElement).findByRole("button", { name: "Mira" });
  },
};

export const SessionsLoading: Story = {
  parameters: {
    episode: { ...recordedEpisode, hang: ["/api/record/sessions"] },
  },
  play: async ({ canvasElement }) => {
    await within(canvasElement).findByRole("button", { name: "Mira" });
  },
};

export const SessionsError: Story = {
  parameters: { episode: recordedEpisode },
  play: async ({ canvasElement }) => {
    await within(canvasElement).findByRole("button", { name: "Mira" });
  },
};

export const GuestNoSessions: Story = {
  parameters: { episode: { ...recordedEpisode, role: "viewer" } },
  play: async ({ canvasElement }) => {
    await within(canvasElement).findByRole("button", { name: "Mira" });
  },
};
