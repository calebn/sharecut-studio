import type { Meta, StoryObj } from "@storybook/react-vite";
import { type CSSProperties, useState } from "react";
import { fn, userEvent, within } from "storybook/test";
import {
  portaledOverlayParameters,
  viewportStoryParameters,
} from "../storybook/storyLayout";
import { ScriptPane, type ScriptPaneProps } from "./ScriptPane";
import {
  CUT,
  cutMark,
  hugeTurn,
  longScript,
  MUTED,
  patchWords,
  RTL_TURNS,
  SCRIPT_TURNS,
  spanPatch,
  suggestedMark,
} from "./scriptFixtures";
import type { ScriptCaret, ScriptSelection, ScriptSpan } from "./scriptPieces";

const meta: Meta<typeof ScriptPane> = {
  title: "System/ScriptPane",
  component: ScriptPane,
  tags: ["autodocs"],
  args: {
    turns: SCRIPT_TURNS,
    onCaret: fn(),
    onSelect: fn(),
    onSelectionStart: fn(),
    onSelectionChange: fn(),
    onSelectionEnd: fn(),
    onFixText: fn(),
    onSeek: fn(),
    onPrimary: fn(),
    onClearSelection: fn(),
    onSeamSelect: fn(),
    onSuggestionSelect: fn(),
    onSeekTurn: fn(),
    onSpeaker: fn(),
    onUserScroll: fn(),
    onFind: fn(),
    onNextUnsure: fn(),
    onShowCutTextChange: fn(),
    onFollowChange: fn(),
    onBackToPlayhead: fn(),
  },
  parameters: {
    ...viewportStoryParameters,
    ...portaledOverlayParameters,
    docs: {
      ...viewportStoryParameters.docs,
      description: {
        component:
          "The transcript as a document (design-system element 14), view only. A 40 px header holds find, the unsure-words chip, the show-cut-text eye and the follow pin; below it, each turn has an 88 px margin with the speaker's 20 px avatar and first name, and the words run as plain text. Below 28.5 rem of Script width (456 px at default text size) the speaker, time and any (muted) note sit on one row above the text, which takes the full width; when the Script is wide enough (about 55 rem) the 68-character text column is centred and the margin hangs to its left. There are no modes: a click places the caret and seeks, Shift extends, and the arrows move among words, cut pills and suggested runs (Left and Right by place, Up and Down by line, Home and End; Shift selects from the real anchor). The words, pills and runs are one tab stop. Space is left to Play/Pause; Enter selects a word, or runs the primary of a selection. Esc clears the selection. Alt+Shift+Left grows the selection at its start and Alt+Shift+Right shrinks it from the start. A words selection shows two grips, one at each end, that drag by word (see Stages/Edit/ScriptPane SelectionHandles), and a cut pill inside it takes the selection tint. Left from a turn's first word enters the margin, where Up and Down walk the speaker's name and the time and Right returns to the words. The host owns what each intent does, and may omit the callbacks it does not serve, as a guest's pane does.\n\nWord states. The playing word has a 2 px accent underline. A cut collapses into a Seam pill with the removed length, or, with the eye on, shows struck. A suggested cut is the hatched Suggestion run. Muted words are grey behind a speaker-slash glyph. Find hits take a tint and the current one an outline. A word whose suppression was set by hand, muted or not, carries a small lock in its top corner, with the lock note as its title; the word sheet explains it and offers Return to automatic. Unsure words have a dotted underline. Words just restored sit on the keep tint until the next action. A selection is the selection tint, and a caret is a 2 px bar before a word, in the person's colour when it is somebody else's.\n\nStatus. Loading shows the skeleton. Transcribing shows a Status row with the percent and the time still to come. No transcript shows the Cover with the one button that starts the job. Out of date shows a Status row with Update. When follow is off a Back to playhead pill sits at the bottom centre. A guest reads, selects and comments; the pane marks itself read only.\n\nThe pane scrolls inside its host's height. The pane reports a hand scroll through onUserScroll so the host can turn follow off, and scrollToWord on its ref lands a word in view. It draws the turns it is given, so a host that virtualizes passes a window of turns with the episode's word indices. Under a coarse pointer the header buttons, the cut pill, the speaker's name and the time are 44 px tall and hit-testable all over. A word and a suggested run keep the height of their line (26 or 28 px) and the width of the word: a 44 px region would reach into the lines above and below and take their presses, so running text is the one place the 44 px floor is the line pitch.\n\nGestures. A click or tap places a caret and seeks, and a double-click or long press selects a word. A mouse drag selects from the pressed word to the word under the pointer across turns (a pill or run in the way is taken whole), Shift-click and Shift-drag extend, a triple-click selects its sentence, and a double-tap, or Enter or F2 on a selected word, asks the host for Fix text; typing never does. On touch a long press selects the word and shows the grips, and moving on extends it; a swipe before the hold scrolls. Esc, a lost pointer, a blur or a second finger cancel a drag. The browser's own text selection is off in the pane and the copy event copies the selected words. The Gestures stories show what the pane tells the host in a log under the pane.\n\n**Motion.** None. The playing underline and the restored tint are static.",
      },
    },
  },
};

export default meta;
type Story = StoryObj<typeof ScriptPane>;

const frame: CSSProperties = {
  blockSize: "34rem",
  maxBlockSize: "100dvh",
  border: "1px solid var(--color-border)",
};

const phoneFrame: CSSProperties = { ...frame, inlineSize: "22.5rem" };

function Live({ width, ...props }: ScriptPaneProps & { width?: string }) {
  const [selection, setSelection] = useState<ScriptSelection | null>(
    props.selection ?? null,
  );
  const [caret, setCaret] = useState<number | undefined>(undefined);
  const [showCutText, setShowCutText] = useState(props.showCutText ?? false);
  const [following, setFollowing] = useState(props.following ?? true);
  const carets: readonly ScriptCaret[] =
    caret === undefined
      ? (props.carets ?? [])
      : [{ before: caret }, ...(props.carets ?? []).filter((c) => c.person)];
  return (
    <div
      style={
        width
          ? { ...frame, inlineSize: width, maxInlineSize: "100%" }
          : props.layout === "phone"
            ? phoneFrame
            : frame
      }
    >
      <ScriptPane
        {...props}
        selection={selection}
        carets={carets}
        showCutText={showCutText}
        following={following}
        onCaret={(before, from) => {
          props.onCaret?.(before, from);
          setCaret(before);
          setSelection(null);
        }}
        onSelect={(next) => {
          props.onSelect?.(next);
          setSelection(next);
        }}
        onClearSelection={() => {
          props.onClearSelection?.();
          setSelection(null);
        }}
        onSeamSelect={(id) => {
          props.onSeamSelect?.(id);
          setSelection({ kind: "cut", id });
        }}
        onSuggestionSelect={(id) => {
          props.onSuggestionSelect?.(id);
          setSelection({ kind: "suggestion", id });
        }}
        onShowCutTextChange={(next) => {
          props.onShowCutTextChange?.(next);
          setShowCutText(next);
        }}
        onFollowChange={(next) => {
          props.onFollowChange?.(next);
          setFollowing(next);
        }}
      />
    </div>
  );
}

const live: Pick<Story, "render"> = { render: (args) => <Live {...args} /> };

export const Reading: Story = {
  ...live,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(canvas.getByRole("button", { name: "small" }));

    await userEvent.keyboard("{Shift>}{ArrowRight}{ArrowRight}{/Shift}");
  },
};

export const Playing: Story = {
  ...live,
  args: { playing: 8 },
};

export const TwoPlaying: Story = {
  ...live,
  args: { playing: [8, 22] },
};

export const WordsSelected: Story = {
  ...live,
  args: { selection: { kind: "words", anchor: 12, head: 14 }, playing: 3 },
};

export const WithCuts: Story = {
  ...live,
  args: {
    turns: patchWords(SCRIPT_TURNS, {
      ...spanPatch(46, 48, { mark: CUT }),
      ...spanPatch(28, 28, { mark: cutMark("cut-2", 0.3) }),
      ...spanPatch(29, 29, { mark: cutMark("cut-3", 0.4) }),
    }),
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(
      canvas.getByRole("button", { name: "Cut, 1.1 s removed" }),
    );
  },
};

export const ShowCutText: Story = {
  ...live,
  args: {
    showCutText: true,
    turns: patchWords(SCRIPT_TURNS, spanPatch(46, 48, { mark: CUT })),
  },
  play: async ({ canvasElement }) => {
    await userEvent.click(
      within(canvasElement).getByRole("button", { name: "Show cut text" }),
    );
  },
};

export const WithSuggestions: Story = {
  ...live,
  args: {
    turns: patchWords(SCRIPT_TURNS, {
      ...spanPatch(46, 48, { mark: suggestedMark("sugg-1") }),
      ...spanPatch(31, 31, { mark: suggestedMark("sugg-2") }),
      ...spanPatch(32, 32, { mark: suggestedMark("sugg-3") }),
    }),
  },
  play: async ({ canvasElement }) => {
    await userEvent.click(
      within(canvasElement).getByRole("button", {
        name: "Suggested cut: um, you know,",
      }),
    );
  },
};

export const LowConfidence: Story = {
  ...live,
  args: {
    turns: patchWords(SCRIPT_TURNS, {
      26: { lowConfidence: true },
      37: { lowConfidence: true },
      52: { lowConfidence: true },
    }),
  },
};

export const SuspectHallucination: Story = {
  ...live,
  args: {
    turns: patchWords(SCRIPT_TURNS, {
      26: { lowConfidence: true, hallucination: true },
      37: { hallucination: true },
    }),
  },
};

export const LockedWords: Story = {
  ...live,
  args: {
    playing: 37,
    turns: patchWords(SCRIPT_TURNS, {
      ...spanPatch(12, 14, { mark: MUTED }),
      13: { mark: MUTED, locked: true },
      37: { locked: true },
      26: { locked: true, hallucination: true },
    }),
  },
};

export const FindMatches: Story = {
  ...live,
  args: {
    matches: [{ indices: [15] }, { indices: [44] }, { indices: [12, 13, 14] }],
    currentMatch: 2,
  },
};

export const FixTextSlot: Story = {
  ...live,
  args: {
    editing: { start: 12, end: 13 },
    renderEditor: () => (
      <input aria-label="Fix text" defaultValue="small room" />
    ),
  },
};

export const Transcribing: Story = {
  ...live,
  args: {
    turns: SCRIPT_TURNS.slice(0, 2),
    status: { kind: "transcribing", progress: 0.42, notYet: "12:00 to 52:10" },
  },
};

export const NoTranscript: Story = {
  ...live,
  args: { turns: [], status: { kind: "empty", onTranscribe: fn() } },
};

export const OutOfDate: Story = {
  ...live,
  args: { status: { kind: "outOfDate", onUpdate: fn() } },
};

export const Loading: Story = {
  ...live,
  args: { turns: [], status: { kind: "loading", elapsedMs: 1000 } },
};

export const GuestSuggester: Story = {
  ...live,
  args: {
    guest: "suggester",
    selection: { kind: "words", anchor: 12, head: 14 },
    turns: patchWords(SCRIPT_TURNS, {
      ...spanPatch(46, 48, { mark: suggestedMark("sugg-1") }),
    }),
  },
};

export const GuestViewer: Story = {
  render: (args) => (
    <div style={frame}>
      <ScriptPane turns={args.turns} guest="viewer" playing={8} />
    </div>
  ),
};

export const Phone: Story = {
  ...live,
  args: {
    layout: "phone",
    playing: 8,
    following: false,
    selection: { kind: "words", anchor: 12, head: 14 },
    turns: patchWords(SCRIPT_TURNS, spanPatch(46, 48, { mark: CUT })),
  },
};

export const BackToPlayhead: Story = {
  ...live,
  args: { playing: 8, following: false },
};

export const Turns: Story = {
  ...live,
  args: {
    playing: 22,
    carets: [
      { before: 45 },
      { before: 30, person: { name: "Joss", colorIndex: 2 } },
    ],
  },
};

export const JustRestored: Story = {
  ...live,
  args: {
    turns: patchWords(SCRIPT_TURNS, spanPatch(46, 48, { restored: true })),
  },
};

export const WaitingToSend: Story = {
  ...live,
  args: {
    turns: patchWords(SCRIPT_TURNS, {
      ...spanPatch(12, 12, { waiting: "cut" }),
      ...spanPatch(14, 14, { waiting: "mute" }),
      ...spanPatch(16, 16, { waiting: "cut", waitingSuggestion: true }),
    }),
  },
};

export const MutedWords: Story = {
  ...live,
  args: {
    turns: patchWords(SCRIPT_TURNS, spanPatch(12, 14, { mark: MUTED })),
  },
};

const mutedTrackTurns = SCRIPT_TURNS.map((turn) =>
  turn.speakerId === "maya" ? { ...turn, trackMuted: true as const } : turn,
);

const mutedTrackArgs = {
  turns: patchWords(mutedTrackTurns, {
    ...spanPatch(12, 14, { mark: MUTED }),
    ...spanPatch(6, 7, { mark: suggestedMark("s1") }),
    ...spanPatch(8, 9, { waiting: "cut" }),
  }),
};

export const MutedTrack: Story = {
  ...live,
  args: mutedTrackArgs,
};

export const MutedTrackPhone: Story = {
  ...live,
  args: { ...mutedTrackArgs, layout: "phone", following: false },
};

const narrowTurns = SCRIPT_TURNS.map((turn) =>
  turn.speakerId === "maya" ? { ...turn, trackMuted: true as const } : turn,
);

export const NarrowPane: Story = {
  render: (args) => <Live {...args} width="23.4375rem" />,
  args: { turns: narrowTurns, following: false },
};

export const ScriptFocus: Story = {
  render: (args) => <Live {...args} width="80rem" />,
  args: { following: false },
};

export const MarginKeys: Story = {
  ...live,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    canvas.getByRole("button", { name: "Thanks" }).focus();
    await userEvent.keyboard("{ArrowLeft}");

    await userEvent.keyboard("{Enter}");

    await userEvent.keyboard("{ArrowDown}");

    await userEvent.keyboard("{ArrowRight}");
  },
};

export const EscClears: Story = {
  ...live,
  args: { selection: { kind: "words", anchor: 12, head: 14 } },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    canvas.getByRole("button", { name: "small (selected)" }).focus();
    await userEvent.keyboard("{Alt>}{Shift>}{ArrowRight}{/Shift}{/Alt}");

    await userEvent.keyboard("{Escape}");
  },
};

/** The host the gesture stories share: local selection, a Fix text field and a log of what the pane told it. */
function GestureLive(props: ScriptPaneProps) {
  const [selection, setSelection] = useState<ScriptSelection | null>(
    props.selection ?? null,
  );
  const [editing, setEditing] = useState<ScriptSpan | null>(null);
  const [log, setLog] = useState<readonly string[]>([]);
  const note = (line: string) => setLog((all) => [...all.slice(-4), line]);
  const phone = props.layout === "phone";
  return (
    <div style={phone ? phoneStack : stack}>
      <div style={phone ? phoneFrame : frame}>
        <ScriptPane
          {...props}
          selection={selection}
          editing={editing}
          renderEditor={() => (
            <input
              aria-label="Fix text"
              defaultValue="fixing"
              ref={(el) => el?.focus()}
            />
          )}
          onSelect={(next) => {
            props.onSelect?.(next);
            setSelection(next);
          }}
          onClearSelection={() => {
            props.onClearSelection?.();
            setSelection(null);
          }}
          onSelectionStart={(anchor, gesture) => {
            note(`start ${anchor} ${gesture.source} ${gesture.intent}`);
            return props.onSelectionStart?.(anchor, gesture);
          }}
          onSelectionChange={(anchor, head, gesture) => {
            note(`change ${anchor} to ${head}`);
            props.onSelectionChange?.(anchor, head, gesture);
          }}
          onSelectionEnd={(anchor, head, gesture) => {
            note(
              `end ${anchor} to ${head} ${gesture.committed ? "committed" : "cancelled"}`,
            );
            props.onSelectionEnd?.(anchor, head, gesture);
          }}
          onFixText={(span, via) => {
            note(`fix ${span.start} to ${span.end} by ${via}`);
            props.onFixText?.(span, via);
            setEditing(span);
          }}
        />
      </div>
      <ol aria-label="What the pane told the host" style={logStyle}>
        {log.map((line, at) => (
          // biome-ignore lint/suspicious/noArrayIndexKey: the log only appends and shifts
          <li key={`${at}-${line}`}>{line}</li>
        ))}
      </ol>
    </div>
  );
}

const stack: CSSProperties = { display: "grid", gap: "var(--space-3)" };
const phoneStack: CSSProperties = { ...stack, inlineSize: "22.5rem" };
const logStyle: CSSProperties = {
  margin: 0,
  paddingInlineStart: "1.25rem",
  minBlockSize: "5.5rem",
  font: "var(--font-size-small) var(--font-family-mono)",
  overflowWrap: "anywhere",
};

const gest: Pick<Story, "render"> = {
  render: (args) => <GestureLive {...args} />,
};

/** jsdom has no layout, so a play that aims at where a word is drawn runs only in a real browser; the unit tests cover jsdom. */
const noLayout = (el: Element) => el.getBoundingClientRect().width === 0;

const centreOf = (el: Element) => {
  const r = el.getBoundingClientRect();
  return { clientX: r.x + r.width / 2, clientY: r.y + r.height / 2 };
};

type Kind = { pointerId: number; pointerType: "mouse" | "touch" };
const MOUSE: Kind = { pointerId: 1, pointerType: "mouse" };
const TOUCH: Kind = { pointerId: 2, pointerType: "touch" };

/** One pointer event at an element's centre, as the browser would send it. */
function pointer(
  type: "pointerdown" | "pointermove" | "pointerup",
  target: Element,
  kind: Kind,
) {
  target.dispatchEvent(
    new PointerEvent(type, {
      bubbles: true,
      cancelable: true,
      composed: true,
      isPrimary: true,
      button: 0,
      buttons: type === "pointerup" ? 0 : 1,
      ...kind,
      ...centreOf(target),
    }),
  );
}

/** A mouse drag: press on one word, move to another and, unless `keep`, let go. */
function dragBetween(from: HTMLElement, to: HTMLElement, keep = false) {
  pointer("pointerdown", from, MOUSE);
  pointer("pointermove", to, MOUSE);
  if (!keep) pointer("pointerup", to, MOUSE);
}

export const MouseDrag: Story = {
  ...gest,
  play: async ({ canvasElement }) => {
    if (noLayout(canvasElement)) return;
    const canvas = within(canvasElement);
    dragBetween(
      canvas.getByRole("button", { name: "small" }),
      canvas.getByRole("button", { name: "one." }),
    );
  },
};

export const DragAcrossTurns: Story = {
  ...gest,
  play: async ({ canvasElement }) => {
    if (noLayout(canvasElement)) return;
    const canvas = within(canvasElement);
    dragBetween(
      canvas.getByRole("button", { name: "large" }),
      canvas.getByRole("button", { name: "having" }),
    );
  },
};

export const DragThroughACut: Story = {
  ...gest,
  args: {
    turns: patchWords(SCRIPT_TURNS, spanPatch(13, 14, { mark: CUT })),
  },
  play: async ({ canvasElement }) => {
    if (noLayout(canvasElement)) return;
    const canvas = within(canvasElement);
    dragBetween(
      canvas.getByRole("button", { name: "small" }),
      canvas.getByRole("button", { name: "sound" }),
    );
  },
};

export const DragStaysUncommittedUntilRelease: Story = {
  ...gest,
  play: async ({ canvasElement }) => {
    if (noLayout(canvasElement)) return;
    const canvas = within(canvasElement);
    dragBetween(
      canvas.getByRole("button", { name: "small" }),
      canvas.getByRole("button", { name: "sound" }),
      true,
    );
  },
};

export const EscapeCancelsDrag: Story = {
  ...gest,
  args: { selection: { kind: "words", anchor: 0, head: 1 } },
  play: async ({ canvasElement }) => {
    if (noLayout(canvasElement)) return;
    const canvas = within(canvasElement);
    dragBetween(
      canvas.getByRole("button", { name: "small" }),
      canvas.getByRole("button", { name: "sound" }),
      true,
    );
    await userEvent.keyboard("{Escape}");
  },
};

export const ShiftClickExtends: Story = {
  ...gest,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const user = userEvent.setup();
    await user.click(canvas.getByRole("button", { name: "small" }));

    await user.keyboard("{Shift>}");
    await user.click(canvas.getByRole("button", { name: "sound" }));
    await user.keyboard("{/Shift}");
  },
};

export const ClickPlacesACaret: Story = {
  ...gest,
  play: async ({ canvasElement }) => {
    await userEvent.click(
      within(canvasElement).getByRole("button", { name: "small" }),
    );
  },
};

export const DoubleClickSelectsAWord: Story = {
  ...gest,
  play: async ({ canvasElement }) => {
    await userEvent.dblClick(
      within(canvasElement).getByRole("button", { name: "small" }),
    );
  },
};

export const TripleClickSelectsSentence: Story = {
  ...gest,
  play: async ({ canvasElement }) => {
    await userEvent.tripleClick(
      within(canvasElement).getByRole("button", { name: "small" }),
    );
  },
};

export const EnterAndF2FixText: Story = {
  ...gest,
  args: { selection: { kind: "words", anchor: 12, head: 14 } },
  play: async ({ canvasElement }) => {
    within(canvasElement)
      .getByRole("button", { name: "room (selected)" })
      .focus();
    await userEvent.keyboard("{F2}");
  },
};

export const TypingNeverEdits: Story = {
  ...gest,
  args: { selection: { kind: "words", anchor: 12, head: 14 } },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    canvas.getByRole("button", { name: "room (selected)" }).focus();
    await userEvent.keyboard("cxim.a");
  },
};

export const TouchLongPressThenDrag: Story = {
  ...gest,
  args: { layout: "phone" },
  play: async ({ canvasElement }) => {
    if (noLayout(canvasElement)) return;
    const canvas = within(canvasElement);
    const from = canvas.getByRole("button", { name: "small" });
    const to = canvas.getByRole("button", { name: "sound" });
    pointer("pointerdown", from, TOUCH);
    await canvas.findByRole("button", { name: "small (selected)" });
    pointer("pointermove", to, TOUCH);
    pointer("pointerup", to, TOUCH);
  },
};

export const RightToLeftTurn: Story = {
  ...gest,
  args: { turns: RTL_TURNS },
  play: async ({ canvasElement }) => {
    if (noLayout(canvasElement)) return;
    const canvas = within(canvasElement);
    dragBetween(
      canvas.getByRole("button", { name: "לכולם" }),
      canvas.getByRole("button", { name: "להקלטה" }),
    );
  },
};

export const LongTranscript: Story = {
  ...gest,
  args: { turns: longScript(60) },
};

/** The gesture host with nothing played, for the real-browser specs to drive. */
export const Gestures: Story = { ...gest };

export const PhoneGestures: Story = {
  ...gest,
  args: { layout: "phone" },
};

export const RtlGestures: Story = {
  ...gest,
  args: { turns: RTL_TURNS },
};

export const LongGestures: Story = {
  ...gest,
  args: { turns: longScript(60) },
};

/**
 * Axe rules the jsdom run (allStories.test.tsx) turns off for HugeGestures. The story is one 1500-word turn, about 3000 nodes
 * under one parent, and each of these four costs 4.5 to 5.6 s on its own there (unloaded, node 22, 4 cores), against a 5 s limit
 * for the whole story. Their cost grows faster than the word count: button-name takes 1.0 s at 500 words, 1.9 s at 1000 and
 * 5.6 s at 1500. Turning off three of the four still leaves 4 to 4.7 s, so all four go; the whole run then takes 0.6 s unloaded
 * and 0.8 s under three busy loops. Every other rule stays on.
 *
 * What is lost: tabindex now runs nowhere for this story (the ScriptPane meta already switches region off for every story),
 * and button-name and nested-interactive run only in Playwright (e2e/axe.ts, tags wcag2a and wcag2aa). region and tabindex are
 * best-practice rules that Playwright never runs.
 *
 * LongGestures (60 turns of 24 words) keeps every rule: its axe run is 3.3 s cold with all rules and about 2.7 s with these four
 * and aria-allowed-attr off, because its cost is spread over many rules, so no rule choice makes it fast.
 */
const slowSharedCostRules = [
  "button-name",
  "nested-interactive",
  "region",
  "tabindex",
];

export const HugeGestures: Story = {
  ...gest,
  args: { turns: hugeTurn(1500) },
  parameters: {
    a11y: {
      config: {
        rules: slowSharedCostRules.map((id) => ({ id, enabled: false })),
      },
    },
  },
};
