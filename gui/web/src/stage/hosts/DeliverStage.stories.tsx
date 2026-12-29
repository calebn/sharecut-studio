import type { Meta, StoryObj } from "@storybook/react-vite";
import { fn, userEvent, waitFor, within } from "storybook/test";
import {
  portaledOverlayParameters,
  studioViewports,
  viewportStoryParameters,
} from "../../storybook/storyLayout";
import { episode } from "../../test/episodeFixture";
import { EXPORT_PRESETS } from "../../test/exportPresets";
import { episodeBeforeEach, withEpisode } from "../../test/withEpisode";
import { StageFrame } from "../frame/StageFrame";
import { ExportFlowProvider } from "./exportFlow";
import { StageHost, type StageHostProps } from "./StageHost";
import { ShareFlowProvider } from "./shareFlow";
import { loadAllStages } from "./stageCode";

const PIPELINE = {
  export_presets: EXPORT_PRESETS,
  config: {
    export: {
      wav: true,
      formats: [{ ext: "mp3", codec: "libmp3lame", bitrate_kbps: 128 }],
    },
    master: { integrated_lufs: -16, true_peak_db: -1.5 },
  },
};

const meta: Meta<StageHostProps> = {
  loaders: [loadAllStages],
  title: "Stages/Deliver/Host",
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
      <ExportFlowProvider>
        <ShareFlowProvider>
          <div data-daw-app-chrome>
            <Story />
          </div>
        </ShareFlowProvider>
      </ExportFlowProvider>
    ),
  ],
  parameters: {
    ...viewportStoryParameters,
    ...portaledOverlayParameters,
    viewport: { options: studioViewports },
    episode: {
      state: { stage: "deliver" },
      responses: { "/api/pipeline/config": PIPELINE },
    },
    docs: {
      description: {
        component:
          "The Deliver stage host: Readiness, Chapters and Clips with their edits saved to the project, the project's export formats with Export, its progress and its outcome, the exported files it lists (including exports of a selection), then the Listen link entry point. Host only.\n\n**Motion.** None. A readiness row changes state in one frame when its cause is fixed.",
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

export const Ready: Story = {
  parameters: {
    episode: {
      project: episode({
        comments: [],
        edit_impact: { ...episode().edit_impact, pending_review_count: 0 },
      }),
      state: { stage: "deliver" },
    },
  },
};

export const ExportFormats: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await waitFor(() => {
      if (!canvasElement.querySelector(".dv-wide, .dv-page"))
        throw new Error("Deliver has not drawn");
    });
    const row = canvasElement.querySelector<HTMLElement>(
      '[data-output-row="episode"] [data-row-control]',
    );
    if (row) await userEvent.click(row);
    await canvas.findByRole("group", { name: "Formats" });
  },
};

export const ItemsOpen: Story = {
  play: async ({ canvasElement }) => {
    await userEvent.click(
      await within(canvasElement).findByRole("button", {
        name: "Fix suggestions",
      }),
    );
  },
};

export const Empty: Story = {
  parameters: { episode: { project: NO_TRACKS, state: { stage: "deliver" } } },
};

export const Loading: Story = {
  parameters: { episode: { state: { stage: "deliver", project: null } } },
};

export const LoadError: Story = {
  args: { loadFailure: FAILURE },
  parameters: { episode: { state: { stage: "deliver", project: null } } },
  play: async ({ canvasElement }) => {
    const host = canvasElement.querySelector<HTMLElement>(
      "[data-stage-host='deliver']",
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

export const GuestCommenter: Story = {
  args: { guestShare: true },
  parameters: { episode: { role: "commenter", state: { stage: "deliver" } } },
};
