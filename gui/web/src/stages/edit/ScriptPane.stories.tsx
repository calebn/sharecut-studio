import type { Meta, StoryObj } from "@storybook/react-vite";
import { useRef, useState } from "react";
import { fn, userEvent, waitFor, within } from "storybook/test";
import {
  portaledOverlayParameters,
  viewportStoryParameters,
} from "../../storybook/storyLayout";
import { ActionBar, SelectionCount } from "../../system/ActionBar";
import { PEOPLE } from "../../system/prepareFixtures";
import { ScriptPane, type ScriptPaneProps } from "../../system/ScriptPane";
import {
  CUT,
  MUTED,
  patchWords,
  replaceSpan,
  SCRIPT_TURNS,
  spanPatch,
  suggestedMark,
  textOfSpan,
} from "../../system/scriptFixtures";
import type { ScriptSpan, ScriptTurn } from "../../system/scriptPieces";
import { spanOf } from "../../system/scriptSelection";
import { FixTextField } from "./FixTextField";
import { SpeakerPopover } from "./SpeakerPopover";
import { scriptFrame, useLiveScript, useSelectionAnchor } from "./scriptDemo";

const meta: Meta<typeof ScriptPane> = {
  title: "Stages/Edit/ScriptPane",
  component: ScriptPane,
  args: {
    turns: SCRIPT_TURNS,
    onCaret: fn(),
    onSelect: fn(),
    onSeek: fn(),
    onSeamSelect: fn(),
    onSuggestionSelect: fn(),
    onClearSelection: fn(),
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
          "The Script pane in the Edit stage: the System pane with the Action bar over a selection, at the 400 px split width, in Script focus (Shift+T, the pane on its own at the stage width) and on a phone with the dock. The pane is a view; these stories keep the selection, the caret and the edits in local state so Shift and the arrows, the selection handles, Esc and Fix text all work.\n\nSelection. Shift with the arrows extends by word (Up and Down by line); Alt+Shift+Left grows the selection at its start and Alt+Shift+Right shrinks it from the start; Esc clears it; the two handles drag an end by word. Fix text opens an inline field over the selected words: Enter or a click outside commits, Esc puts the words back, and focus returns to the first word. The speaker's name opens the speaker popover, and Left from a turn's first word walks the keyboard into the margin.\n\n**Motion.** None.",
      },
    },
  },
};

export default meta;
type Story = StoryObj<typeof ScriptPane>;

const WORD_VERBS = [
  { id: "hear" },
  { id: "comment" },
  { id: "fixText" },
] as const;

type EditProps = {
  args: ScriptPaneProps;
  width: string;
  phone?: boolean;
  editing?: ScriptSpan;
  /** A commit with this text is refused, as a stale correction would be. */
  refuse?: string;
};

function Edit({
  args,
  width,
  phone = false,
  editing: initial,
  refuse,
}: EditProps) {
  const [turns, setTurns] = useState<readonly ScriptTurn[]>(args.turns);
  const [editing, setEditing] = useState<ScriptSpan | null>(initial ?? null);
  const { pane, selection, setSelection } = useLiveScript({ ...args, turns });
  const [host, anchor] = useSelectionAnchor(selection, editing !== null);
  const span = spanOf(selection);
  const verbs = (
    <>
      {phone && span && !editing ? (
        <ActionBar
          placement={{ form: "dock" }}
          items={WORD_VERBS}
          primary={{ id: "cut" }}
          onVerb={(id) => id === "fixText" && setEditing(span)}
        />
      ) : null}
      {!phone && anchor && span && !editing ? (
        <ActionBar
          placement={{ form: "floating", anchorRef: anchor }}
          leading={<SelectionCount count={span.end - span.start + 1} />}
          items={WORD_VERBS}
          primary={{ id: "cut" }}
          onVerb={(id) => id === "fixText" && setEditing(span)}
        />
      ) : null}
    </>
  );
  return (
    <div ref={host} style={scriptFrame(width)}>
      <ScriptPane
        {...pane}
        layout={phone ? "phone" : "desktop"}
        editing={editing}
        renderEditor={(open) => (
          <FixTextField
            value={textOfSpan(turns, open)}
            label={
              open.end > open.start
                ? `Fix text, ${open.end - open.start + 1} words`
                : "Fix text"
            }
            onDone={(text) => {
              if (text !== null && text === refuse) {
                return "The transcript changed. Try again.";
              }
              setEditing(null);
              if (text === null) return;
              setTurns(replaceSpan(turns, open, text));
              setSelection({
                kind: "words",
                anchor: open.start,
                head: open.start + text.split(" ").length - 1,
              });
            }}
          />
        )}
      />
      {verbs}
    </div>
  );
}

const edit =
  (width: string, extra: Partial<EditProps> = {}): Story["render"] =>
  (args) => <Edit args={args} width={width} {...extra} />;

export const WithActionBar: Story = {
  render: edit("25rem"),
  args: { selection: { kind: "words", anchor: 12, head: 14 }, playing: 3 },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await canvas.findByRole("button", { name: "Cut" });
    canvas.getByRole("button", { name: "can (selected)" }).focus();
    await userEvent.keyboard("{Shift>}{ArrowRight}{/Shift}");
  },
};

export const CutsAndSuggestions: Story = {
  render: edit("25rem"),
  args: {
    playing: 22,
    selection: { kind: "cut", id: "cut-1" },
    turns: patchWords(SCRIPT_TURNS, {
      ...spanPatch(46, 48, { mark: CUT }),
      ...spanPatch(31, 33, { mark: suggestedMark("sugg-1") }),
      ...spanPatch(12, 13, { mark: MUTED }),
      26: { lowConfidence: true },
      37: { lowConfidence: true },
    }),
  },
  play: async ({ canvasElement }) => {
    await userEvent.click(
      within(canvasElement).getByRole("button", { name: /^Suggested cut: / }),
    );
  },
};

export const PhoneWithDock: Story = {
  render: edit("22.5rem", { phone: true }),
  args: { selection: { kind: "words", anchor: 12, head: 14 }, playing: 3 },
};

export const ScriptFocus: Story = {
  render: edit("100%"),
  args: {
    playing: 8,
    selection: { kind: "words", anchor: 12, head: 14 },
    turns: patchWords(SCRIPT_TURNS, {
      ...spanPatch(46, 48, { mark: CUT }),
      26: { lowConfidence: true },
    }),
  },
};

export const SelectionHandles: Story = {
  render: edit("25rem"),
  args: { selection: { kind: "words", anchor: 12, head: 14 } },
};

export const SelectionByKeyboard: Story = {
  render: edit("25rem"),
  args: { selection: { kind: "words", anchor: 12, head: 14 } },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    canvas.getByRole("button", { name: "can (selected)" }).focus();
    await userEvent.keyboard("{Shift>}{ArrowRight}{ArrowRight}{/Shift}");
    canvas.getByRole("button", { name: "small (selected)" }).focus();
    await userEvent.keyboard("{Alt>}{Shift>}{ArrowRight}{/Shift}{/Alt}");
    canvas.getByRole("button", { name: "like (selected)" }).focus();
    await userEvent.keyboard("{Alt>}{Shift>}{ArrowLeft}{/Shift}{/Alt}");
    await userEvent.keyboard("{Escape}");
    await waitFor(() => {
      if (canvasElement.querySelector(".sys-handle") !== null) {
        throw new Error("Selection still shown");
      }
    });
  },
};

export const PhoneSelectionHandles: Story = {
  render: edit("22.5rem", { phone: true }),
  args: { selection: { kind: "words", anchor: 12, head: 14 } },
};

export const FixTextOpen: Story = {
  render: edit("25rem", { editing: { start: 12, end: 12 } }),
  args: { selection: { kind: "words", anchor: 12, head: 12 } },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    canvas.getByRole("textbox", { name: "Fix text" });
    await userEvent.keyboard("tiny{Escape}");
    await userEvent.click(
      await canvas.findByRole("button", { name: "Fix text" }),
    );
    await userEvent.keyboard("smaller{Enter}");
  },
};

export const FixTextMultiWord: Story = {
  render: edit("25rem", { editing: { start: 12, end: 14 } }),
  args: { selection: { kind: "words", anchor: 12, head: 14 } },
  play: async ({ canvasElement }) => {
    within(canvasElement).getByRole("textbox", { name: "Fix text, 3 words" });
    await userEvent.keyboard("tiny studio{Enter}");
  },
};

export const FixTextAcrossTurns: Story = {
  render: edit("25rem", { editing: { start: 18, end: 22 } }),
  args: { selection: { kind: "words", anchor: 18, head: 22 } },
  play: async ({ canvasElement }) => {
    within(canvasElement).getByRole("textbox", { name: "Fix text, 5 words" });
    await userEvent.keyboard("{Escape}");
  },
};

export const FixTextRefused: Story = {
  render: edit("25rem", { editing: { start: 12, end: 12 }, refuse: "stale" }),
  args: { selection: { kind: "words", anchor: 12, head: 12 } },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    canvas.getByRole("textbox", { name: "Fix text" });
    await userEvent.keyboard("stale{Enter}");
    await canvas.findByRole("alert");
    await userEvent.keyboard(
      "{Backspace}{Backspace}{Backspace}{Backspace}{Backspace}fresh{Enter}",
    );
  },
};

function SpeakerChange({ args }: { args: ScriptPaneProps }) {
  const [turns, setTurns] = useState<readonly ScriptTurn[]>(args.turns);
  const [open, setOpen] = useState<string | null>(null);
  const anchor = useRef<HTMLElement | null>(null);
  const turn = turns.find((t) => t.id === open);
  const { pane } = useLiveScript({ ...args, turns });
  const move = (id: string, person: (typeof PEOPLE)[number]) =>
    setTurns(
      turns.map((t) =>
        t.id === open ? { ...t, speakerId: id, speaker: person } : t,
      ),
    );
  return (
    <div style={{ display: "flex", flexWrap: "wrap", gap: "var(--space-5)" }}>
      <div style={scriptFrame("25rem")}>
        <ScriptPane
          {...pane}
          onSpeaker={(turnId, button) => {
            anchor.current = button;
            setOpen(turnId);
          }}
          onSeekTurn={fn()}
        />
      </div>
      {turn ? (
        <SpeakerPopover
          people={PEOPLE}
          currentId={turn.speakerId}
          anchorRef={anchor}
          onClose={() => setOpen(null)}
          onPick={(id) => {
            const person = PEOPLE.find((p) => p.id === id);
            if (person) move(id, person);
          }}
          onRename={fn()}
          onAddSpeaker={(name) =>
            move(`new-${name}`, { id: `new-${name}`, name, colorIndex: 5 })
          }
        />
      ) : null}
    </div>
  );
}

export const SpeakerChangeByKeyboard: Story = {
  render: (args) => <SpeakerChange args={args} />,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    canvas.getByRole("button", { name: "Thanks" }).focus();
    await userEvent.keyboard("{ArrowLeft}");
    await userEvent.keyboard("{Enter}");
    const picker = within(document.body);
    await waitFor(async () => {
      const anneke = await picker.findByRole("radio", { name: /^Anneke/ });
      if (document.activeElement !== anneke) {
        throw new Error("Focus has not landed");
      }
    });
    await userEvent.keyboard("{ArrowDown}");
    await userEvent.keyboard("{Enter}");
    await waitFor(() => {
      if (picker.queryByRole("dialog") !== null) throw new Error("Still open");
    });
  },
};
