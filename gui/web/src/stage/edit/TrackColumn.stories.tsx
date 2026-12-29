import type { Meta, StoryObj } from "@storybook/react-vite";
import { userEvent, within } from "storybook/test";
import { bindPlaybackMeterSource } from "../../audio/playbackMeterSource";
import { useDawStore } from "../../state/dawStore";
import {
  studioViewports,
  viewportStoryParameters,
} from "../../storybook/storyLayout";
import { episode, MIRA, TOMAS } from "../../test/episodeFixture";
import { sampleTrack } from "../../test/fixtures";
import { episodeBeforeEach, withEpisode } from "../../test/withEpisode";
import type { TrackColumnProps } from "./TrackColumn";
import { TrackColumn } from "./TrackColumn";

type Args = TrackColumnProps & { framePhone?: boolean };

const BED = "music-bed";

const tracks = [
  sampleTrack({
    id: MIRA,
    label: "Mira",
    speaker: "Mira",
    duration_sec: 120,
  }),
  sampleTrack({
    id: TOMAS,
    label: "Tomas",
    speaker: "Tomas",
    duration_sec: 120,
  }),
  sampleTrack({
    id: BED,
    label: "Music bed",
    role: "music",
    duration_sec: 120,
  }),
];

const withTracks = (patch: Record<string, Partial<(typeof tracks)[number]>>) =>
  episode({
    tracks: tracks.map((track) => ({ ...track, ...patch[track.id] })),
  });

const meta: Meta<Args> = {
  title: "Stages/Edit/TrackColumn",
  component: TrackColumn,
  beforeEach: episodeBeforeEach,
  args: { form: "default", showSoloChip: true },
  decorators: [
    withEpisode,
    (Story, context) => (
      <div
        className={`stage-frame stage-frame--${context.args.framePhone ? "phone" : "desktop"}`}
        style={{ inlineSize: "fit-content", minBlockSize: 0 }}
      >
        <div
          className="timeline-area"
          style={{
            ["--lane-height" as string]: "72px",
            overflow: "visible",
            inlineSize: context.args.framePhone ? undefined : "40rem",
          }}
        >
          <Story />
        </div>
      </div>
    ),
  ],
  parameters: {
    ...viewportStoryParameters,
    viewport: { options: studioViewports },
    episode: { project: withTracks({}) },
    docs: {
      description: {
        component:
          "The Edit stage's track header column (design-system element 16 in the timeline): the corner above the headers, one `System/TrackHeader` per track in a lane-high slot, the Edit + row and the well that deselects. It wires each header to the store: Mute and Solo run the track commands, the level saves the track volume, Shift with Up or Down moves the track, a drag from the header reorders (drop on another header), and the ring follows the live playback level at about 8 Hz without redrawing the column. A stale stem hollows the ring and says why; a clip light lit in playback shows a danger ring until the Track inspector clears it.\n\nThe desktop and tablet shells use the 168 px form, where the first press opens the details; the phone shell uses the 56 px avatar form, where the first tap selects the track, pressing the selected track again (or Inspect) opens its details, and the mix lives in the Mix sheet. Solo on stays in the corner as the system has no part for it. Touch has no drag to reorder: use Shift with Up or Down on a keyboard, or Move up and Move down in the track's details.\n\n**Motion.** None.",
      },
    },
  },
};

export default meta;
type Story = StoryObj<Args>;

const header = (canvas: ReturnType<typeof within>, name: string) =>
  canvas.getByRole("button", { name });

export const Desktop: Story = {
  play: async ({ canvasElement }) => {
    await within(canvasElement).findByRole("group", { name: "Tracks" });
  },
};

export const Tablet: Story = {
  globals: { viewport: { value: "tablet", isRotated: false } },
  play: async ({ canvasElement }) => {
    await within(canvasElement).findByRole("group", { name: "Tracks" });
  },
};

export const Phone: Story = {
  args: { form: "phone", showSoloChip: false, framePhone: true },
  globals: { viewport: { value: "mobile360", isRotated: false } },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await canvas.findByRole("group", { name: "Tracks" });
    await userEvent.click(header(canvas, "Tomas"));
  },
};

export const Selected: Story = {
  parameters: { episode: { selection: { kind: "track", trackId: TOMAS } } },
};

export const Muted: Story = {
  parameters: {
    episode: {
      project: withTracks({ [MIRA]: { muted: true } }),
      state: { viewerMute: { [TOMAS]: true } },
    },
  },
};

export const Soloed: Story = {
  parameters: { episode: { state: { soloTracks: { [TOMAS]: true } } } },
};

export const SnapToggle: Story = {
  play: async ({ canvasElement }) => {
    await userEvent.click(
      within(canvasElement).getByRole("button", { name: "Snap to cut points" }),
    );
  },
};

export const Rebuilding: Story = {
  parameters: {
    episode: { project: withTracks({ [TOMAS]: { stem_is_fresh: false } }) },
  },
};

export const Playing: Story = {
  beforeEach: () => {
    const unbind = bindPlaybackMeterSource({
      read: (id) => (id === MIRA ? [0.5] : [0.05]),
    });
    useDawStore.setState({ isPlaying: true, sourcePreview: null });
    return () => {
      useDawStore.setState({ isPlaying: false });
      unbind();
    };
  },
};

export const Clipped: Story = {
  beforeEach: () => {
    const unbind = bindPlaybackMeterSource({ read: () => [1] });
    useDawStore.setState({ isPlaying: true, sourcePreview: null });
    return () => {
      useDawStore.setState({ isPlaying: false });
      unbind();
    };
  },
};

export const Reordering: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    header(canvas, "Mira").focus();
    await userEvent.keyboard("{Shift>}{ArrowDown}{/Shift}");
  },
};

export const Loading: Story = {
  parameters: { episode: { state: { project: null } } },
};
