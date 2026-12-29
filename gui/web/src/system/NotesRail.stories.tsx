import type { Meta, StoryObj } from "@storybook/react-vite";
import { useState } from "react";
import { fn, userEvent, within } from "storybook/test";
import {
  isolatedStoryParameters,
  viewportStoryParameters,
} from "../storybook/storyLayout";
import { openDialogByLauncher } from "../test/storyDialog";
import { Button } from "../ui";
import type { DrawerDetent } from "../ui/BottomSheet";
import { NotesRail, type NotesRailProps } from "./NotesRail";
import type { NoteItem } from "./notesRailModel";
import { Sheet } from "./Sheet";

const MARKER_ROSA: NoteItem = {
  id: "m1",
  kind: "marker",
  author: { id: "p_rosa", name: "Rosa Diaz", colorIndex: 2 },
  time: "12:01",
};
const NOTE_MAYA: NoteItem = {
  id: "n1",
  kind: "note",
  author: { id: "p_maya", name: "Maya Chen", colorIndex: 0 },
  text: "Jon's mic drops out here.",
  time: "12:02",
  visibility: "everyone",
};
const NOTE_ROSA: NoteItem = {
  id: "n2",
  kind: "note",
  author: { id: "p_rosa", name: "Rosa Diaz", colorIndex: 2 },
  text: "Can we keep the laugh in this take?",
  time: "12:04",
  visibility: "everyone",
};
const MARKER_MAYA: NoteItem = {
  id: "m2",
  kind: "marker",
  author: { id: "p_maya", name: "Maya Chen", colorIndex: 0 },
  time: "12:09",
};
const SESSION_MAYA: NoteItem = {
  id: "n3",
  kind: "note",
  author: { id: "p_maya", name: "Maya Chen", colorIndex: 0 },
  text: "Start with the cold open, then the interview.",
  time: null,
  visibility: "everyone",
};
const PRIVATE_ROSA: NoteItem = {
  id: "n4",
  kind: "note",
  author: { id: "p_rosa", name: "Rosa Diaz", colorIndex: 2 },
  text: "Jon's level is low, lift him before the break.",
  time: "12:06",
  visibility: "hosts",
};

const MIXED = [
  MARKER_ROSA,
  NOTE_MAYA,
  NOTE_ROSA,
  MARKER_MAYA,
  SESSION_MAYA,
] satisfies NoteItem[];

const meta: Meta<typeof NotesRail> = {
  title: "Stages/Record/NotesRail",
  component: NotesRail,
  tags: ["autodocs"],
  args: {
    items: [],
    viewer: "host",
    selfId: "p_maya",
    draft: "",
    onDraftChange: fn(),
    draftTime: null,
    onClearTime: fn(),
    everyone: false,
    onEveryoneChange: fn(),
    onSend: fn(),
    paused: false,
    onSelect: fn(),
  },
  decorators: [
    (Story) => (
      <div style={{ blockSize: "36rem", display: "flex" }}>
        <Story />
      </div>
    ),
  ],
  parameters: {
    ...viewportStoryParameters,
    docs: {
      ...viewportStoryParameters.docs,
      description: {
        component:
          'The Comments rail: a 320 px column in the Record room. Markers and comments are one chronological list of QueueRow comment rows (the same row Review uses, so a comment looks the same before and after it lands). A marker reads "Marker" with the comment-pin glyph; a comment shows its text, clamped to one line with the full text as its title. A session-level comment has no time chip. A hosts-only comment carries a lock. The composer is one field with the time chip at its left (clear it to make a session comment) and the post arrow inside: Enter posts, Shift+Enter starts a new line. The field grows with a comment that wraps, up to six lines, then scrolls; the chip and the arrow stay on its last line. Post is off until the draft has words, and says why. The "Everyone" toggle appears for host and producers only; text notes default to host and producers only unless the room setting or per-note toggle widens them, while markers and a guest\'s own notes always stay visible.\n\n**Motion.** None in this slice. The new row settling into the list and the post arrow come later.',
      },
    },
  },
};

export default meta;
type Story = StoryObj<typeof NotesRail>;

/**
 * Holds the draft, the pinned time, the Everyone choice and the list so the
 * stories type and send for real. The caller's handlers still run.
 */
function LiveRail({
  items,
  draft,
  draftTime,
  everyone,
  selfId,
  onSend,
  onEveryoneChange,
  ...rest
}: NotesRailProps) {
  const [list, setList] = useState(items);
  const [text, setText] = useState(draft);
  const [time, setTime] = useState(draftTime);
  const [all, setAll] = useState(everyone);
  return (
    <NotesRail
      {...rest}
      selfId={selfId}
      items={list}
      draft={text}
      onDraftChange={setText}
      draftTime={time}
      onClearTime={() => setTime(null)}
      everyone={all}
      onEveryoneChange={
        onEveryoneChange
          ? (next) => {
              setAll(next);
              onEveryoneChange(next);
            }
          : undefined
      }
      onSend={(note) => {
        onSend(note);
        setList((prev) => [
          ...prev,
          {
            id: `sent-${prev.length + 1}`,
            kind: "note",
            author: {
              id: selfId,
              name: selfId === "p_rosa" ? "Rosa Diaz" : "Maya Chen",
              colorIndex: 0,
            },
            text: note.text,
            time: note.time,
            visibility: note.everyone ? "everyone" : "hosts",
          },
        ]);
        setText("");
      }}
    />
  );
}

export const Empty: Story = {
  args: { items: [] },
  render: (args) => <LiveRail {...args} />,
};

export const WithNotesAndMarkers: Story = {
  args: { items: MIXED },
  render: (args) => <LiveRail {...args} />,
};

/** A room on its second take: each take's clock restarts, so a divider names the take. */
export const AcrossTakes: Story = {
  args: {
    items: [
      { ...NOTE_MAYA, id: "t1", time: "0:42", take: 1 },
      { ...NOTE_ROSA, id: "t2", time: "0:10", take: 2 },
      { ...MARKER_ROSA, id: "t2m", time: "0:30", take: 2 },
    ],
  },
  render: (args) => <LiveRail {...args} />,
};

export const Drafting: Story = {
  args: {
    items: MIXED,
    draftTime: "12:04",
    onSend: fn(),
  },
  render: (args) => <LiveRail {...args} />,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    // The row for the 12:04 comment shares the time, so scope to the composer's chip.

    await userEvent.type(
      canvas.getByRole("textbox", { name: "Add a comment" }),
      "Is this under three seconds of dead air?{enter}",
    );
  },
};

export const DraftingTwoLines: Story = {
  args: { items: MIXED, draftTime: "12:04" },
  render: (args) => <LiveRail {...args} />,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const field = canvas.getByRole("textbox", { name: "Add a comment" });
    // Heights need real layout; jsdom has none.
    if (canvasElement.getBoundingClientRect().width === 0) return;
    await document.fonts.ready;
    await userEvent.type(
      field,
      "The cold open runs long, so let's cut the first story and start on the laugh",
    );
    await userEvent.click(
      canvas.getByRole("button", {
        name: "12:04, clear time to make this a session comment",
      }),
    );
    // The observer reports on the next frame and measures on the one after.
    await new Promise(requestAnimationFrame);
    await new Promise(requestAnimationFrame);
    await new Promise(requestAnimationFrame);
    await userEvent.type(
      field,
      "{shift>}{enter}{/shift}two{shift>}{enter}{/shift}three{shift>}{enter}{/shift}four{shift>}{enter}{/shift}five{shift>}{enter}{/shift}six{shift>}{enter}{/shift}seven",
    );
    await userEvent.clear(field);
  },
};

export const Paused: Story = {
  args: { items: MIXED, paused: true },
  render: (args) => <LiveRail {...args} />,
};

export const PrivateToHost: Story = {
  args: { items: [...MIXED, PRIVATE_ROSA], viewer: "host" },
  render: (args) => <LiveRail {...args} />,
};

export const GuestViewerSettingOff: Story = {
  args: {
    items: [MARKER_ROSA, { ...NOTE_MAYA, visibility: "hosts" }, PRIVATE_ROSA],
    viewer: "guest",
    selfId: "p_maya",
  },
  render: (args) => <LiveRail {...args} />,
};

export const GuestViewerSettingOn: Story = {
  args: {
    items: [MARKER_ROSA, NOTE_MAYA, NOTE_ROSA, PRIVATE_ROSA],
    viewer: "guest",
    selfId: "p_maya",
  },
  render: (args) => <LiveRail {...args} />,
};

function PhoneRail({
  startAt,
  ...args
}: NotesRailProps & { startAt: DrawerDetent }) {
  const [open, setOpen] = useState(false);
  const [detent, setDetent] = useState<DrawerDetent>(startAt);
  return (
    <>
      <Button onClick={() => setOpen(true)}>Open comments</Button>
      <Sheet
        form="bottom"
        title="Comments"
        open={open}
        onClose={() => setOpen(false)}
        detent={detent}
        onDetentChange={setDetent}
      >
        <LiveRail {...args} />
      </Sheet>
    </>
  );
}

function phoneStory(startAt: DrawerDetent): Story {
  return {
    args: { items: MIXED },
    globals: { viewport: { value: "mobile360", isRotated: false } },
    parameters: isolatedStoryParameters,
    decorators: [],
    render: (args) => <PhoneRail {...args} startAt={startAt} />,
    play: async ({ canvasElement, viewMode }) => {
      if (viewMode === "docs") return;
      await openDialogByLauncher(canvasElement, {
        launcherName: "Open comments",
        dialogName: "Comments",
      });
    },
  };
}

// In peek the strip is as tall as its content, so the composer sits under a
// short list; the phone list caps its height so a long list cannot hide it.
export const Phone: Story = phoneStory("peek");
export const PhoneSheetHalf: Story = phoneStory("half");
