import type { Meta, StoryObj } from "@storybook/react-vite";
import { expect, fn, userEvent, waitFor, within } from "storybook/test";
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

export const Reading: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(await word(canvas, /^Welcome/)).toBeVisible();
    await expect(
      canvas.getAllByRole("button", { name: /, change speaker$/ }).length,
    ).toBeGreaterThan(0);
    await expect(
      canvas.getByRole("button", { name: /unsure words?, go to the next/ }),
    ).toBeVisible();
  },
};

const AfterCutFrame = (props: ScriptHostProps) => {
  useDawKeymapListener();
  return (
    <div style={scriptFrame("100%")}>
      <ScriptHost {...props} />
    </div>
  );
};

const selectedKey = (canvasElement: HTMLElement) =>
  canvasElement
    .querySelector(".sys-script-word[data-selected]")
    ?.getAttribute("data-word-key");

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
    await waitFor(() => expect(selectedKey(canvasElement)).toBeTruthy());
    const second = selectedKey(canvasElement);
    await expect(second).not.toBe(cut);
    await expect(document.activeElement).toHaveAttribute(
      "data-word-key",
      second ?? "",
    );
    await userEvent.keyboard("{Tab}");
    await waitFor(() => expect(selectedKey(canvasElement)).not.toBe(second));
    await userEvent.keyboard("{Shift>}{Tab}{/Shift}");
    await waitFor(() => expect(selectedKey(canvasElement)).toBe(second));
  },
};

export const Playing: Story = {
  parameters: {
    episode: {
      project: episode(),
      state: { playheadSec: PLAYHEAD_SEC, transcriptFollowPlayhead: true },
    },
  },
  play: async ({ canvasElement }) => {
    await waitFor(() =>
      expect(
        within(canvasElement).getAllByRole("button", { current: true }),
      ).toHaveLength(1),
    );
  },
};

export const Selected: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(await word(canvas, /^Welcome/));
    await userEvent.keyboard("{Shift>}{ArrowRight}{ArrowRight}{/Shift}");
    await waitFor(() =>
      expect(
        canvasElement.querySelectorAll(".sys-script-word[data-selected]"),
      ).toHaveLength(3),
    );
  },
};

const openFix = async (canvasElement: HTMLElement) => {
  const canvas = within(canvasElement);
  await userEvent.dblClick(await word(canvas, /^Welcome/));
  await userEvent.keyboard("{Enter}");
  await expect(
    await canvas.findByRole("textbox", { name: /^Fix text/ }),
  ).toHaveFocus();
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
    await waitFor(() =>
      expect(canvas.getByRole("search")).toHaveTextContent(/\d+ of \d+/),
    );
    await expect(
      await canvas.findByRole("button", { name: /^Cut all \d+$/ }),
    ).toBeVisible();
    await userEvent.click(canvas.getByRole("button", { name: "Show replace" }));
    await expect(
      await canvas.findByRole("button", { name: "Replace all" }),
    ).toBeVisible();
    await expect(
      await canvas.findByRole("button", { name: "Replace" }),
    ).toBeVisible();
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
    await expect(
      await within(document.body).findByRole("radio", { name: /Mira/ }),
    ).toBeChecked();
    await waitFor(() =>
      expect(
        within(document.body).getByRole("radio", { name: /Tomas/ }),
      ).toBeVisible(),
    );
  },
};

const guestPlay = async (
  { canvasElement }: { canvasElement: HTMLElement },
  speakers: boolean,
  fixes = false,
) => {
  const canvas = within(canvasElement);
  await expect(await word(canvas, /^Welcome/)).toBeVisible();
  await expect(
    canvas.queryAllByRole("button", { name: /, change speaker$/ }).length > 0,
  ).toBe(speakers);
  await userEvent.dblClick(await word(canvas, /^Welcome/));
  if (fixes) {
    await userEvent.keyboard("{F2}");
    await canvas.findByRole("textbox");
    await userEvent.keyboard("{Escape}");
  } else await expect(canvas.queryByRole("textbox")).toBeNull();
};

export const GuestViewer: Story = {
  parameters: { episode: { project: episode(), role: "viewer" } },
  play: async (context) => {
    await guestPlay(context, false);
    await expect(
      within(context.canvasElement).getByText("Read only"),
    ).toBeVisible();
  },
};

export const GuestCommenter: Story = {
  parameters: { episode: { project: episode(), role: "commenter" } },
  play: async (context) => {
    await guestPlay(context, false);
    await expect(
      within(context.canvasElement).getByText(
        "You can comment and suggest edits",
      ),
    ).toBeVisible();
    await userEvent.dblClick(
      await word(within(context.canvasElement), /^Welcome/),
    );
    await waitFor(() =>
      expect(
        context.canvasElement.querySelector(".sys-script-word[data-selected]"),
      ).not.toBeNull(),
    );
  },
};

export const EditShareGuest: Story = {
  parameters: { episode: { project: episode(), role: "editor" } },
  play: async (context) => {
    await guestPlay(context, true, true);
    const canvas = within(context.canvasElement);
    await userEvent.click(
      await canvas.findByRole("button", { name: "Find in transcript" }),
    );
    await canvas.findByRole("searchbox", { name: "Find" });
    await expect(
      await canvas.findByRole("button", { name: "Show replace" }),
    ).toBeInTheDocument();
  },
};

export const Loading: Story = {
  parameters: { episode: { project: loadingEpisode(episode()) } },
  play: async ({ canvasElement }) => {
    await waitFor(() =>
      expect(
        within(canvasElement).queryByRole("button", { name: /^Welcome/ }),
      ).toBeNull(),
    );
    await expect(
      canvasElement.querySelector("[aria-busy='true']"),
    ).not.toBeNull();
  },
};

export const Empty: Story = {
  args: { onTranscribe: fn() },
  parameters: { episode: { project: noTranscriptEpisode(episode()) } },
  play: async ({ canvasElement, args }) => {
    await userEvent.click(
      await within(canvasElement).findByRole("button", { name: /Transcribe/ }),
    );
    await expect(args.onTranscribe).toHaveBeenCalledOnce();
  },
};

const liveRun = (overrides?: Partial<PipelineJobSnapshot>) => () => {
  useDawStore.getState().setPipelineJob(transcribeRun(overrides));
  return () => useDawStore.getState().setPipelineJob(null);
};

export const Transcribing: Story = {
  args: { onTranscribe: fn() },
  parameters: { episode: { project: noTranscriptEpisode(episode()) } },
  beforeEach: liveRun(),
  play: async ({ canvasElement, args }) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByText("Transcribing")).toBeVisible();
    await expect(canvas.queryByText(/%/)).toBeNull();
    await expect(
      canvas.queryByRole("button", { name: /Transcribe/ }),
    ).toBeNull();
    await expect(args.onTranscribe).not.toHaveBeenCalled();
  },
};

export const TranscribingOverWords: Story = {
  beforeEach: liveRun({ only_step: "transcribe_tracks" }),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const label = await canvas.findByText("Transcribing");
    await expect(label).toBeVisible();
    const glyph = label
      .closest(".sys-status-line")!
      .querySelector(".sys-glyph")!;
    const [row, mark] = [label, glyph].map((el) => el.getBoundingClientRect());
    await expect(
      Math.abs(row!.top + row!.height / 2 - (mark!.top + mark!.height / 2)),
    ).toBeLessThan(4);
    const header = label.closest(".sys-script-header")!.getBoundingClientRect();
    await expect(row!.bottom).toBeLessThanOrEqual(header.bottom);
    await userEvent.click(await word(canvas, /^Welcome/));
    await userEvent.keyboard("{Enter}");
    await expect(
      canvas.queryByRole("textbox", { name: /^Fix text/ }),
    ).toBeNull();
  },
};

export const NoTranscriptBusy: Story = {
  args: { onTranscribe: fn() },
  parameters: { episode: { project: noTranscriptEpisode(episode()) } },
  beforeEach: liveRun({ project_path: "/tmp/another-episode.sharecut" }),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      await canvas.findByRole("button", { name: /Transcribe/ }),
    ).toBeVisible();
    await expect(canvas.queryByText("Transcribing")).toBeNull();
  },
};

export const OutOfDate: Story = {
  args: { status: { kind: "outOfDate", onUpdate: fn() } },
  play: async ({ canvasElement }) => {
    await expect(
      await within(canvasElement).findByRole("button", { name: /Update/ }),
    ).toBeVisible();
  },
};

export const Windowed: Story = {
  parameters: { episode: { project: longEpisode(episode()) } },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await canvas.findAllByRole("group", { name: /, \d+:\d+$/ });
    const drawn = canvas.getAllByRole("group", { name: /, \d+:\d+$/ }).length;
    await expect(drawn).toBeGreaterThan(0);
    await expect(drawn).toBeLessThan(420);
  },
};

export const Phone: Story = {
  ...phone,
  play: async ({ canvasElement }) => {
    await expect(await word(within(canvasElement), /^Welcome/)).toBeVisible();
  },
};

const mutedTrackPlay: Story["play"] = async ({ canvasElement }) => {
  const canvas = within(canvasElement);
  const [group] = await canvas.findAllByRole("group", { name: /\(muted\), / });
  if (!group) throw new Error("Expected a muted turn");
  await expect(group).toHaveAttribute("data-track-muted", "");
  await expect(
    canvas.getAllByRole("button", { name: /\(muted\), change speaker$/ })
      .length,
  ).toBeGreaterThan(0);
};

export const MutedTrack: Story = {
  parameters: { episode: { project: mutedTrackEpisode(episode()) } },
  play: mutedTrackPlay,
};

export const MutedTrackPhone: Story = {
  ...phone,
  parameters: { episode: { project: mutedTrackEpisode(episode()) } },
  play: mutedTrackPlay,
};
