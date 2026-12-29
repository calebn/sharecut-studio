import type { Meta, StoryObj } from "@storybook/react-vite";
import { fn, userEvent, waitFor, within } from "storybook/test";
import { useDawStore } from "../../state/dawStore";
import {
  portaledOverlayParameters,
  studioViewports,
  viewportStoryParameters,
} from "../../storybook/storyLayout";
import { episode } from "../../test/episodeFixture";
import { pipelineJobSnapshot } from "../../test/fixtures";
import { episodeBeforeEach, withEpisode } from "../../test/withEpisode";
import { StageFrame } from "../frame/StageFrame";
import { StageHost, type StageHostProps } from "./StageHost";
import { loadAllStages } from "./stageCode";

const meta: Meta<StageHostProps> = {
  loaders: [loadAllStages],
  title: "Stages/Prepare/Host",
  component: StageHost,
  beforeEach: episodeBeforeEach,
  render: ({ guestShare, loadFailure }) => (
    <StageFrame guestShare={guestShare}>
      {(viewAnchor) => (
        <>
          <StageHost
            viewAnchor={viewAnchor}
            guestShare={guestShare}
            loadFailure={loadFailure}
          />
        </>
      )}
    </StageFrame>
  ),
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
    episode: { state: { stage: "prepare" } },
    docs: {
      description: {
        component:
          "The Prepare stage host: the Prepare view bound to the project and the pipeline job. Sources (Import audio, Record, the voices), Getting ready (the five rows, with Advanced steps in a sheet), Help the transcriber (names and terms, Cleanup) and the hand-off to Review or Edit. Import starts the work by itself; a missing model shows a Get row and the work goes on after it downloads. Host only.\n\n**Motion.** None of its own. Processing progress comes from the pipeline job and the Stage bar badge; the hand-off button changes label and weight in one frame.",
      },
    },
  },
  globals: { viewport: { value: "desktop", isRotated: false } },
};

export default meta;
type Story = StoryObj<StageHostProps>;

const phone = {
  globals: { viewport: { value: "mobile360", isRotated: false } },
} as const;

const NO_TRACKS = episode({
  tracks: [],
  clips: { tracks: {}, clip_count: 0 },
  timeline_duration_sec: 0,
  transcript: { utterances: [] },
});

const FAILURE = {
  source: "shell",
  cause: { audience: "host", kind: "not-answering" },
  name: "Rosa and Maya",
  onRetry: fn(),
} as const;

export const Default: Story = {};

export const Running: Story = {
  parameters: {
    episode: {
      state: {
        stage: "prepare",
        pipelineJob: pipelineJobSnapshot({ status: "running" }),
      },
    },
  },
};

export const Empty: Story = {
  parameters: { episode: { project: NO_TRACKS, state: { stage: "prepare" } } },
};

export const Loading: Story = {
  parameters: { episode: { state: { stage: "prepare", project: null } } },
};

export const LoadError: Story = {
  args: { loadFailure: FAILURE },
  parameters: { episode: { state: { stage: "prepare", project: null } } },
  play: async ({ canvasElement }) => {
    const host = canvasElement.querySelector<HTMLElement>(
      "[data-stage-host='prepare']",
    );
    await userEvent.click(
      await within(host as HTMLElement).findByRole("button", {
        name: "Try again",
      }),
    );
  },
};

export const Phone: Story = {
  ...phone,
};

export const PhoneEmpty: Story = {
  ...phone,
  parameters: { episode: { project: NO_TRACKS, state: { stage: "prepare" } } },
};

export const GuestEditor: Story = {
  args: { guestShare: true },
  parameters: { episode: { role: "editor", state: { stage: "prepare" } } },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await canvas.findByText("This link can't open that");
    await userEvent.click(canvas.getByRole("button", { name: /^Go to Edit/ }));
    await waitFor(() => {
      if (useDawStore.getState().stage !== "edit") {
        throw new Error("Still on Prepare");
      }
    });
  },
};
