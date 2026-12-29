import type { Meta, StoryObj } from "@storybook/react-vite";
import { fn, userEvent, within } from "storybook/test";
import { useDawKeymapListener } from "../../../keymap/listener";
import { scriptFrame } from "../../../stages/edit/scriptDemo";
import { useDawStore } from "../../../state/dawStore";
import {
  isolatedStoryParameters,
  portaledOverlayParameters,
} from "../../../storybook/storyLayout";
import { episode } from "../../../test/episodeFixture";
import { transcribeRun } from "../../../test/scriptHostKit";
import { episodeBeforeEach } from "../../../test/withEpisode";
import type { PipelineJobSnapshot } from "../../../types/pipeline";
import { recordingNameOf } from "./cutToast";
import { ScriptHost, type ScriptHostProps } from "./ScriptHost";
import {
  loadingEpisode,
  longEpisode,
  mutedTrackEpisode,
  noTranscriptEpisode,
  PLAYHEAD_SEC,
  splitLanesEpisode,
} from "./scriptHostFixtures";
import { scriptModelFor } from "./scriptHostModel";
import { wordKey } from "./scriptModel";
import { forgetHeldFixText } from "./useScriptFixText";

const meta: Meta<ScriptHostProps> = {
  title: "Stages/Edit/ScriptHost",
  component: ScriptHost,
  beforeEach: (context) => {
    forgetHeldFixText();
    return episodeBeforeEach(context);
  },
  render: (props) => (
    <div style={scriptFrame(props.layout === "phone" ? "22.5rem" : "100%")}>
      <ScriptHost {...props} />
    </div>
  ),
  parameters: {
    ...isolatedStoryParameters,
    ...portaledOverlayParameters,
    episode: { project: episode() },
    docs: {
      ...isolatedStoryParameters.docs,
      description: {
        component:
          "The Script of the Edit stage: the project's transcript from the store, drawn by the System Script pane and wired to the editing commands. A click places the caret and seeks, Shift and the arrows select, and the selection goes to the store as a track range (or a time range when it crosses tracks). Fix text opens on Enter, F2 or a double-tap and commits one correction; the speaker's name opens the speaker popover; Find searches the whole transcript and its Replace all runs through the preview. The playhead is followed until the reader scrolls, and Back to playhead returns. Past 150 turns the host hands the pane a window of turns around the playhead or the reader.\n\nWhat a person may do is set by the callbacks the host gives the pane. A Viewer reads and seeks; a Commenter also selects; an Edit link selects and renames speakers but cannot Fix text or Replace. The statuses Loading, Transcribing (a live run that transcribes this project) and No transcript come from the store; Out of date comes from the `status` prop, because the store has no source for it yet. Transcribe starts the run in place and the host stays in Edit; the Script shows Transcribing with its percent. When the speech model is not installed it hands the episode to Prepare, which offers the model and starts the run once it is in. The host has no error state of its own: a transcript that fails to load is the stage's load failure, which the frame draws.\n\n**Motion.** None. The playing underline and selection are static.",
      },
    },
  },
  globals: { viewport: { value: "desktop", isRotated: false } },
};

export default meta;
type Story = StoryObj<ScriptHostProps>;

const phone = {
  args: { layout: "phone" },
  globals: { viewport: { value: "mobile360", isRotated: false } },
} as const;

const word = (canvas: ReturnType<typeof within>, name: RegExp | string) =>
  canvas.findByRole("button", { name });

const guestPlay = async (
  { canvasElement }: { canvasElement: HTMLElement },
  fixes = false,
) => {
  const canvas = within(canvasElement);
  await word(canvas, /^Welcome/);

  await userEvent.dblClick(await word(canvas, /^Welcome/));
  if (fixes) {
    await userEvent.keyboard("{F2}");
    await canvas.findByRole("textbox");
    await userEvent.keyboard("{Escape}");
  }
};

export const Reading: Story = {};

const AfterCutFrame = (props: ScriptHostProps) => {
  useDawKeymapListener();
  return (
    <div style={scriptFrame("100%")}>
      <ScriptHost {...props} />
    </div>
  );
};

export const AfterCutNextOccurrence: Story = {
  render: (props) => <AfterCutFrame {...props} />,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const [first] = await canvas.findAllByRole("button", { name: /^Let's/ });
    if (!first) throw new Error("Expected Let's word button");
    await userEvent.click(first);
    const cut = first.getAttribute("data-word-key") ?? "";
    const store = useDawStore.getState();
    if (!store.project) throw new Error("Expected a project");
    const host = scriptModelFor(store.project);
    const index = host.model.refs.findIndex((ref) => wordKey(ref) === cut);
    const fromSec = host.model.seekSecOf(index);
    if (fromSec === null) throw new Error(`Unexpected word key: ${cut}`);
    store.setSelection(null, null);
    store.setAfterCut({
      words: "Let's",
      cutNames: [recordingNameOf(host, index)],
      fromSec,
      head: store.project?.history?.head_id ?? null,
      baseHead: store.project?.history?.head_id ?? null,
      epoch: store.projectEpoch,
      focused: true,
      holdUntil: Number.MAX_SAFE_INTEGER,
      selected: null,
      at: null,
      startedAt: null,
      direction: null,
    });
    await userEvent.keyboard("{Tab}");
  },
};

export const Playing: Story = {
  parameters: {
    episode: {
      project: episode(),
      state: { playheadSec: PLAYHEAD_SEC, transcriptFollowPlayhead: true },
    },
  },
};

export const Selected: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(await word(canvas, /^Welcome/));
    await userEvent.keyboard("{Shift>}{ArrowRight}{ArrowRight}{/Shift}");
  },
};

const openFix = async (canvasElement: HTMLElement) => {
  const canvas = within(canvasElement);
  await userEvent.dblClick(await word(canvas, /^Welcome/));
  await userEvent.keyboard("{Enter}");
  await canvas.findByRole("textbox", { name: /^Fix text/ });
};

export const FixText: Story = {
  play: async ({ canvasElement }) => openFix(canvasElement),
};

export const FixTextPhone: Story = {
  ...phone,
  play: async ({ canvasElement }) => openFix(canvasElement),
};

export const Find: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(
      await canvas.findByRole("button", { name: "Find in transcript" }),
    );
    const field = await canvas.findByRole("searchbox", { name: "Find" });
    await userEvent.type(field, "the");
    await userEvent.click(
      await canvas.findByRole("button", { name: "Show replace" }),
    );
  },
};

export const Speaker: Story = {
  parameters: { episode: { project: splitLanesEpisode(episode()) } },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const [name] = await canvas.findAllByRole("button", {
      name: "Mira, change speaker",
    });
    if (!name) throw new Error("Expected Mira speaker button");
    await userEvent.click(name);
    await within(document.body).findByRole("radio", { name: /Mira/ });
  },
};

export const GuestViewer: Story = {
  parameters: { episode: { project: episode(), role: "viewer" } },
  play: async (context) => {
    await guestPlay(context);
  },
};

export const GuestCommenter: Story = {
  parameters: { episode: { project: episode(), role: "commenter" } },
  play: async ({ canvasElement }) => {
    await userEvent.dblClick(await word(within(canvasElement), /^Welcome/));
  },
};

export const EditShareGuest: Story = {
  parameters: { episode: { project: episode(), role: "editor" } },
  play: async (context) => {
    await guestPlay(context, true);
    const canvas = within(context.canvasElement);
    await userEvent.click(
      await canvas.findByRole("button", { name: "Find in transcript" }),
    );
    await canvas.findByRole("searchbox", { name: "Find" });
    await canvas.findByRole("button", { name: "Show replace" });
  },
};

export const Loading: Story = {
  parameters: { episode: { project: loadingEpisode(episode()) } },
};

export const Empty: Story = {
  args: { onTranscribe: fn() },
  parameters: { episode: { project: noTranscriptEpisode(episode()) } },
};

const liveRun = (overrides?: Partial<PipelineJobSnapshot>) => () => {
  useDawStore.getState().setPipelineJob(transcribeRun(overrides));
  return () => useDawStore.getState().setPipelineJob(null);
};

export const Transcribing: Story = {
  args: { onTranscribe: fn() },
  parameters: { episode: { project: noTranscriptEpisode(episode()) } },
  beforeEach: liveRun(),
};

export const TranscribingOverWords: Story = {
  beforeEach: liveRun({ only_step: "transcribe_tracks" }),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);

    await userEvent.click(await word(canvas, /^Welcome/));
    await userEvent.keyboard("{Enter}");
  },
};

export const NoTranscriptBusy: Story = {
  args: { onTranscribe: fn() },
  parameters: { episode: { project: noTranscriptEpisode(episode()) } },
  beforeEach: liveRun({ project_path: "/tmp/another-episode.sharecut" }),
};

export const OutOfDate: Story = {
  args: { status: { kind: "outOfDate", onUpdate: fn() } },
};

export const Windowed: Story = {
  parameters: { episode: { project: longEpisode(episode()) } },
};

export const Phone: Story = {
  ...phone,
};

export const MutedTrack: Story = {
  parameters: { episode: { project: mutedTrackEpisode(episode()) } },
};

export const MutedTrackPhone: Story = {
  ...phone,
  parameters: { episode: { project: mutedTrackEpisode(episode()) } },
};
