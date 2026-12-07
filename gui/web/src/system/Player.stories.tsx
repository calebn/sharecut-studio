import type { Meta, StoryObj } from "@storybook/react-vite";
import { useState } from "react";
import { expect, fn, userEvent, within } from "storybook/test";
import { largeText } from "../storybook/largeText";
import {
  portaledOverlayParameters,
  viewportStoryParameters,
} from "../storybook/storyLayout";
import type { OverviewTick } from "./OverviewStrip";
import { Player, type PlayerProps } from "./Player";

const peaks = Array.from(
  { length: 64 },
  (_, i) => 0.2 + 0.7 * Math.abs(Math.sin(i * 0.7) * Math.cos(i * 0.23)),
);
const ticks: OverviewTick[] = [
  { at: 0.3, kind: "comment" },
  { at: 0.5, kind: "chapter" },
  { at: 0.75, kind: "chapter" },
];
const chapters = [
  { title: "Cold open", time: "0:00", at: 0 },
  { title: "The long way round", time: "26:05", at: 0.5 },
  { title: "Listener mail", time: "39:08", at: 0.75 },
];

const meta: Meta<typeof Player> = {
  title: "System/Player",
  component: Player,
  tags: ["autodocs"],
  argTypes: {
    state: {
      control: "select",
      options: ["ready", "loading", "mix-updating", "error"],
    },
    status: { control: "text" },
  },
  args: {
    form: "bar",
    playing: false,
    time: "12:04",
    total: "52:10",
    duration: 3130,
    title: "Episode 14",
    chapters,
    chapter: 0,
    peaks,
    ticks,
    playhead: 0.23,
    speed: { rate: 1, next: 1.25, onCycle: fn() },
    onPlayPause: fn(),
    onSkip: fn(),
    onHearOriginal: fn(),
    onComment: fn(),
    onClearSolo: fn(),
    onExpand: fn(),
    onCollapse: fn(),
    onRetry: fn(),
    onChapter: fn(),
  },
  decorators: [
    (Story) => (
      <div style={{ paddingBlockStart: "var(--space-5)" }}>
        <Story />
      </div>
    ),
  ],
  parameters: {
    ...viewportStoryParameters,
    ...portaledOverlayParameters,
    docs: {
      ...viewportStoryParameters.docs,
      description: {
        component:
          "Bar form: one row, 56 px at default text. Time, cuts and the speed button on the left, back 15 s, Play and forward 15 s in the center, then A/B, Comment and the Status pills (following, solo, mix, audio error) on the right. A/B is the segmented control: A is the original, B the edit. Play is ink-filled, not accent. The speed button is one button that steps 1×, 1.25×, 1.5×, 2× and wraps; its name is \"Playback speed, 1.5×\", the change is announced, and while a shuttle scan runs it shows the scan's rate with an accent border and a press ends the scan on the next preset. While following or on a live link whose browser can't keep pitch natural it is aria-disabled, not removed, with its reason as text beside it, while following someone (\"Following Rosa. Speed follows them.\") and on that browser fallback (\"Playback speed isn't available on live links in this browser.\"). The phone bar form has no speed button: tap the time to expand. Off the phone the time opens a Go to time field where 12:04, 12m4s or 754 and Enter seek, Escape or leaving the field puts the time back, and bad text keeps the field open with a message; the expanded card's readout has the same field. Off the phone the bar also draws an Expand player chevron (a 44 px target), only once it has dropped a control: at 40rem and under, at fit level 4 and up, in a short frame, or in an Audio error at 50rem and under. The status text and a name or detail inside a pill are cut short with an ellipsis. Fixed container rules act first: at 60rem and under the status beside an Audio error is hidden visually; at 50rem and under a Status pill is its glyph, the Following detail goes and, in an Audio error, a host's Comment goes; at 40rem and under the skip buttons and the \"/ total\" go; at 22rem and under Stop following and the speed button go and the Following, Updating mix and status pills, the Solo pill's text, the cuts and the speed reason are hidden visually; at 14rem and under the clock is smaller. On top of them the bar measures itself and, only as far as it takes to avoid an overlap, drops the \"/ total\", the Following detail, the Status pills' text, the skip buttons, the cuts, then turns the words Original and Edited into the letters A and B, then, in a bar that draws a speed button (not a phone's), the speed button and its reason, then the hear menu's chevron, then the other pills (Following, Updating mix) and the status, then A/B (the Hear options button returns), and last Comment (a phone Editor guest keeps its Comment, which sits beside the history pair), Retry and the Audio error pill, in that order, so a bar with fewer pills keeps more. The Solo pill is never given up: its glyph and ✕ stay at every level and only its text goes, from level 3. Level 10 also makes the Hear options chevron a fixed 44 px wide, sets the clock to the micro size and closes the gaps and the side padding. A bar with a speed button clips the chevron only at level 8, with the other pills and the status; a bar with no speed button (a phone's) clips it at level 7 and gives up the other pills and the status at level 8. The chevron clips only where A and B are drawn. At level 9, A/B yield to the Hear options chevron; at level 10, Retry and Comment move to the expanded Player. Pills, cuts and the speed reason hidden visually keep their name for assistive tech; the skip buttons, Stop following, the speed button, A and B and a host's Comment leave the bar whole and are in the expanded form (off the phone, reached by the Expand player chevron) or the hear menu. Play and the clock are never given up, and a host's hear menu trigger stays reachable by keyboard. Where A and B are not drawn (level 9 or higher, or in a short frame) the Hear menu's chevron stays visible. In a short frame the bar is one touch-height row: the skip buttons, A and B, Stop following, the speed button and a host's Comment are removed, and the Following and Updating mix pills, the Solo pill's text, the cuts, the speed reason and the status are hidden visually and keep their names; the Solo pill keeps its glyph and ✕. A/B and Comment are kept when measured space permits, even below 22rem. On a 360 or 390 px phone at 200% text, the error badge on the existing expand control signals Retry in the expanded Player. Following has a locate icon on Play as well as a named pill. Expanded status pills and disabled speed reasons wrap, and Comment and Retry have visible labels. The expanded form adds a 4rem Overview strip, a 4rem Play, the speed button first in the actions row and the chapter list; on phone a host shows it in a Sheet. The phone Listen dock puts the speed button in the transport row between the Back, Play and Forward cluster and Comment, 44 px on touch; a folded one-row dock drops it.\n\n**Motion.** The expanded form rises with `--motion-panel` and the Play icon swaps with `--motion-toggle` in the animation pass. The loading ring is static here.",
      },
    },
  },
};

export default meta;
type Story = StoryObj<typeof Player>;

export const Ready: Story = {};
export const Playing: Story = { args: { playing: true } };
export const WithCuts: Story = { args: { cuts: "−4 min 10 s" } };
export const HearOriginalHeld: Story = {
  args: { hearOriginal: true, cuts: "−4 min 10 s" },
  play: async ({ args, canvasElement }) => {
    const canvas = within(canvasElement);
    const original = canvas.getByRole("button", { name: "Original" });
    await expect(original).toHaveAttribute("aria-pressed", "true");
    await expect(
      canvas.getByRole("button", { name: "Edited" }),
    ).toHaveAttribute("aria-pressed", "false");
    await userEvent.click(canvas.getByRole("button", { name: "Edited" }));
    await expect(args.onHearOriginal).toHaveBeenCalledWith(false);
  },
};
export const HearMenu: Story = {
  args: { hearMenu: { mode: "mix", onMode: fn() } },
  play: async ({ args, canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.pointer({
      keys: "[MouseRight]",
      target: canvas.getByRole("group", { name: "Audition" }),
    });
    const body = within(document.body);
    await expect(
      await body.findByRole("menuitemradio", { name: "Full mix" }),
    ).toHaveAttribute("aria-checked", "true");
    await userEvent.click(
      body.getByRole("menuitemradio", { name: "Original" }),
    );
    await expect(args.hearMenu?.onMode).toHaveBeenCalledWith("original");
  },
};
export const Loading: Story = { args: { state: "loading" } };
export const MixUpdating: Story = {
  args: { state: "mix-updating", cuts: "−4 min 10 s" },
  play: async ({ canvasElement }) => {
    await expect(within(canvasElement).getByText("Updating mix")).toBeVisible();
  },
};
export const NoMix: Story = {
  args: { status: "No mix yet" },
  play: async ({ canvasElement }) => {
    await expect(within(canvasElement).getByText("No mix yet")).toBeVisible();
  },
};
export const PlayUnavailable: Story = {
  args: { status: "Import audio to play.", playUnavailable: true },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getByRole("button", { name: "Play" }),
    ).toHaveAccessibleDescription("Import audio to play.");
  },
};
export const AudioError: Story = {
  args: { state: "error" },
  play: async ({ args, canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByText("Audio error")).toBeInTheDocument();
    await userEvent.click(canvas.getByRole("button", { name: "Retry" }));
    await expect(args.onRetry).toHaveBeenCalledOnce();
  },
};
export const Soloed: Story = {
  args: {
    solo: {
      label: "Rosa",
      detail: "Solo Rosa. Other tracks are silent for you only.",
    },
    playing: true,
  },
  play: async ({ args, canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByText("Solo Rosa")).toBeInTheDocument();
    await userEvent.click(canvas.getByRole("button", { name: "Clear solo" }));
    await expect(args.onClearSolo).toHaveBeenCalledOnce();
  },
};
export const Following: Story = {
  args: {
    following: { name: "Rosa", colorIndex: 1 },
    playing: true,
    onUnfollow: fn(),
  },
  play: async ({ canvasElement }) => {
    await expect(canvasElement.querySelector(".sys-play")).toHaveAttribute(
      "data-following",
    );
    await expect(
      canvasElement.querySelector(".sys-player-follow-mark"),
    ).toBeVisible();
    await expect(
      canvasElement.querySelector(".sys-player-following"),
    ).toHaveTextContent("Following Rosa");
  },
};

export const FollowingPartial: Story = {
  args: {
    following: {
      name: "Rosa",
      colorIndex: 1,
      detail: "in Pipeline (host-only) · auditioning FX",
    },
    onUnfollow: fn(),
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getByText("Following Rosa").closest(".pill"),
    ).toHaveAttribute(
      "title",
      "Following Rosa · in Pipeline (host-only) · auditioning FX",
    );
  },
};

export const FollowingGuestListeningInMix: Story = {
  args: {
    guest: true,
    following: {
      name: "Rosa",
      colorIndex: 1,
      detail: "Listening in Mix · auditioning FX",
    },
    onUnfollow: fn(),
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getByText("Following Rosa").closest(".pill"),
    ).toHaveAttribute(
      "title",
      "Following Rosa · Listening in Mix · auditioning FX",
    );
  },
};

function Toggling({
  initialExpanded = false,
  ...args
}: PlayerProps & { initialExpanded?: boolean }) {
  const [expanded, setExpanded] = useState(initialExpanded);
  const [playing, setPlaying] = useState(false);
  return (
    <Player
      {...args}
      form={expanded ? "expanded" : "bar"}
      playing={playing}
      onPlayPause={() => setPlaying((value) => !value)}
      onExpand={() => setExpanded(true)}
      onCollapse={() => setExpanded(false)}
    />
  );
}

export const Phone: Story = {
  render: (args) => <Toggling {...args} />,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(canvas.getByRole("button", { name: "Play" }));
    await expect(canvas.getByRole("button", { name: "Pause" })).toBeVisible();
  },
};

/** Starts expanded, collapses to the bar, and expands again: it ends expanded on purpose, for the sweep and the screenshot. */
export const Expanded: Story = {
  render: (args) => <Toggling {...args} initialExpanded />,
  args: { cuts: "−4 min 10 s" },
  play: async ({ args, canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByRole("list", { name: "Chapters" })).toBeVisible();
    await userEvent.click(
      canvas.getByRole("button", { name: /The long way round/ }),
    );
    await expect(args.onChapter).toHaveBeenCalledWith(1);
    await userEvent.click(
      canvas.getByRole("button", { name: "Collapse player" }),
    );
    await expect(canvas.queryByRole("list", { name: "Chapters" })).toBeNull();
    const expand = canvas.getByRole("button", { name: /Expand player/ });
    await expect(expand).toHaveFocus();
    await userEvent.click(expand);
    await expect(canvas.getByRole("list", { name: "Chapters" })).toBeVisible();
    await expect(
      canvas.getByRole("button", { name: "Collapse player" }),
    ).toHaveFocus();
  },
};

export const TimeInputOpen: Story = {
  args: { onExpand: undefined, onSeekTo: fn() },
  play: async ({ args, canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(canvas.getByRole("button", { name: /Go to time/ }));
    const field = canvas.getByRole("textbox", { name: "Go to time" });
    await expect(field).toHaveFocus();
    await userEvent.keyboard("12m4s{Enter}");
    await expect(args.onSeekTo).toHaveBeenCalledWith(724);
  },
};

export const ExpandedGuest: Story = {
  args: { form: "expanded", guest: true, playing: true },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.queryByRole("button", { name: "Original" })).toBeNull();
    await expect(canvas.getByRole("button", { name: "Comment" })).toBeVisible();
  },
};

/** The expanded Player always has the speed button, first in the actions row; the bar gives it up on a narrow phone. */
export const ExpandedSpeed: Story = {
  render: function Render(args) {
    const [rate, setRate] = useState(1.5);
    const order = [1, 1.25, 1.5, 2];
    return (
      <Player
        {...args}
        speed={{
          rate,
          next: order[(order.indexOf(rate) + 1) % order.length]!,
          onCycle: () =>
            setRate(order[(order.indexOf(rate) + 1) % order.length]!),
        }}
      />
    );
  },
  args: { form: "expanded" },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const button = canvas.getByRole("button", { name: "Playback speed, 1.5×" });
    await expect(button).toBeVisible();
    await expect(button).toHaveAttribute(
      "title",
      "Playback speed 1.5×. Next: 2×",
    );
    await userEvent.click(button);
    await expect(
      canvas.getByRole("button", { name: "Playback speed, 2×" }),
    ).toBeVisible();
    await userEvent.click(
      canvas.getByRole("button", { name: /^Playback speed/ }),
    );
    await expect(
      canvas.getByRole("button", { name: "Playback speed, 1×" }),
    ).toBeVisible();
  },
};

export const BarSpeed: Story = {
  args: { speed: { rate: 1.5, next: 2, onCycle: fn() } },
  play: async ({ args, canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(
      canvas.getByRole("button", { name: "Playback speed, 1.5×" }),
    );
    await expect(args.speed?.onCycle).toHaveBeenCalledOnce();
  },
};

/** A shuttle scan above the chosen speed: the button shows its rate with the accent border. */
export const SpeedScan: Story = {
  args: {
    form: "expanded",
    playing: true,
    speed: { rate: 4, next: 2, scan: true, onCycle: fn() },
  },
  play: async ({ canvasElement }) => {
    await expect(
      within(canvasElement).getByRole("button", { name: "Playback speed, 4×" }),
    ).toHaveAttribute("data-scan");
  },
};

/** While following, the button stays focusable (aria-disabled) with the reason beside it. */
export const SpeedFollowing: Story = {
  args: {
    form: "expanded",
    following: { name: "Rosa", colorIndex: 1 },
    onUnfollow: fn(),
    speed: {
      rate: 1,
      next: 1.25,
      disabledReason: "Following Rosa. Speed follows them.",
      onCycle: fn(),
    },
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const button = canvas.getByRole("button", { name: "Playback speed, 1×" });
    await expect(button).toHaveAttribute("aria-disabled", "true");
    await expect(button).toHaveAccessibleDescription(
      "Following Rosa. Speed follows them.",
    );
    await expect(
      canvas.getByText("Following Rosa. Speed follows them."),
    ).toBeVisible();
  },
};

/** Live links support playback speed by default; in a browser that cannot run the pitch processor, playback falls back to 1× with its reason beside the button. */
export const SpeedLiveEpisode: Story = {
  args: {
    form: "expanded",
    guest: true,
    speed: {
      rate: 1,
      next: 1.25,
      disabledReason:
        "Playback speed isn't available on live links in this browser.",
      onCycle: fn(),
    },
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getByRole("button", { name: "Playback speed, 1×" }),
    ).toHaveAttribute("aria-disabled", "true");
    await expect(
      canvas.getByText(
        "Playback speed isn't available on live links in this browser.",
      ),
    ).toBeVisible();
  },
};

export const ExpandedSpeedLargeText: Story = {
  args: { form: "expanded", speed: { rate: 1.25, next: 1.5, onCycle: fn() } },
  beforeEach: largeText,
  play: async ({ canvasElement }) => {
    await expect(
      within(canvasElement).getByRole("button", {
        name: "Playback speed, 1.25×",
      }),
    ).toBeVisible();
  },
};

export const ExpandedAudioError: Story = {
  args: { form: "expanded", state: "error" },
  play: async ({ args, canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByText("Audio error")).toBeInTheDocument();
    await userEvent.click(canvas.getByRole("button", { name: "Retry" }));
    await expect(args.onRetry).toHaveBeenCalledOnce();
  },
};

/** The phone guest's Listen dock: an always-visible scrubber over the readout and the transport, Chapters first and a labelled Comment last. */
export const Dock: Story = {
  args: {
    form: "dock",
    guest: true,
    onChapters: fn(),
    onSeek: fn(),
    time: "1:26",
    speed: { rate: 1.5, next: 2, onCycle: fn() },
  },
  play: async ({ args, canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getByRole("slider", { name: "Episode overview" }),
    ).toBeVisible();
    for (const name of [
      "Chapters",
      "Back 15 seconds",
      "Play",
      "Forward 15 seconds",
      "Playback speed, 1.5×",
      "Comment at 1:26",
    ])
      await expect(canvas.getByRole("button", { name })).toBeVisible();
    await expect(canvas.queryByRole("button", { name: "Original" })).toBeNull();
    await userEvent.click(canvas.getByRole("button", { name: "Chapters" }));
    await expect(args.onChapters).toHaveBeenCalledOnce();
    await userEvent.click(
      canvas.getByRole("button", { name: "Comment at 1:26" }),
    );
    await expect(args.onComment).toHaveBeenCalledOnce();
  },
};

/** A Viewer has no Comment: the speed button takes the right-hand slot. */
export const DockViewer: Story = {
  args: {
    form: "dock",
    guest: true,
    onChapters: fn(),
    onComment: undefined,
    onSeek: fn(),
    time: "1:26",
    speed: { rate: 1.25, next: 1.5, onCycle: fn() },
  },
  play: async ({ args, canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.queryByRole("button", { name: /^Comment/ })).toBeNull();
    await userEvent.click(
      canvas.getByRole("button", { name: "Playback speed, 1.25×" }),
    );
    await expect(args.speed?.onCycle).toHaveBeenCalledOnce();
  },
};

/** While following, the dock shows the reason in the readout row. */
export const DockFollowing: Story = {
  args: {
    form: "dock",
    guest: true,
    onChapters: fn(),
    onSeek: fn(),
    time: "1:26",
    following: { name: "Rosa", colorIndex: 1, detail: "Listening in Mix" },
    onUnfollow: fn(),
    speed: {
      rate: 1,
      next: 1.25,
      disabledReason: "Following Rosa. Speed follows them.",
      onCycle: fn(),
    },
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getByRole("button", { name: "Playback speed, 1×" }),
    ).toHaveAttribute("aria-disabled", "true");
  },
};

/** A short landscape frame folds the dock to the scrubber over one row. */
export const DockFolded: Story = {
  args: {
    form: "dock",
    guest: true,
    onChapters: fn(),
    onSeek: fn(),
    time: "1:26",
  },
  beforeEach: () => {
    document.documentElement.dataset.frameShort = "";
    return () => {
      delete document.documentElement.dataset.frameShort;
    };
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getByRole("slider", { name: "Episode overview" }),
    ).toBeVisible();
    await expect(
      canvas.getByRole("button", { name: "Comment at 1:26" }),
    ).toBeVisible();
  },
};
