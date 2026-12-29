import type { Meta, StoryObj } from "@storybook/react-vite";
import type { ReactElement } from "react";
import { fn, userEvent, within } from "storybook/test";
import {
  isolatedStoryParameters,
  viewportStoryParameters,
} from "../storybook/storyLayout";
import { openDialogByLauncher } from "../test/storyDialog";
import type { NoteItem } from "./notesRailModel";
import { RoomView, type RoomViewProps } from "./RoomView";
import type { RoomPhase } from "./roomPhase";
import type { RoomPerson } from "./roomViewModel";
import { SessionTargetChip } from "./SessionTargetChip";
import { UnreadStore } from "./useUnreadNotes";

// Fixtures for every story below. Stubbed state only: nothing here is wired.
const MAYA = { name: "Maya Okafor", colorIndex: 0 };
const ANNEKE = { name: "Anneke de Vries", colorIndex: 1 };
const JOSS = { name: "Joss", colorIndex: 2 };
const JON = { name: "Jon", colorIndex: 3 };
const ROSA = { name: "Rosa Diaz", colorIndex: 2 };
const TITLE = "Episode 14: the one about the mic";

const HOST: RoomPerson = {
  role: "host",
  person: MAYA,
  presence: "live",
  connection: "good",
  level: 0.5,
  speaking: true,
};
const JON_YOU: RoomPerson = {
  role: "guest",
  person: JON,
  you: true,
  presence: "live",
  connection: "good",
  level: 0.3,
};
const ANNEKE_GUEST: RoomPerson = {
  role: "guest",
  person: ANNEKE,
  presence: "live",
  connection: "good",
  level: 0.1,
};
const JOSS_GUEST: RoomPerson = {
  role: "guest",
  person: JOSS,
  presence: "live",
  connection: "good",
  level: 0.2,
};
const ROSA_PRODUCER: RoomPerson = {
  role: "producer",
  person: ROSA,
  presence: "live",
};
const PAT_PRODUCER_LEFT: RoomPerson = {
  role: "producer",
  person: { name: "Pat Lee", colorIndex: 4 },
  presence: "left",
};
const ROSA_YOU: RoomPerson = { ...ROSA_PRODUCER, you: true };
const MAYA_YOU: RoomPerson = { ...HOST, you: true };
const JON_JOINING: RoomPerson = {
  role: "guest",
  person: JON,
  presence: "joining",
};
const ANNEKE_SAVING = (done: number): RoomPerson => ({
  ...ANNEKE_GUEST,
  saving: { done, total: 10 },
});
const SAVED_GUESTS: RoomPerson[] = [
  { ...JON_YOU, you: false, saving: "saved" },
  { ...ANNEKE_GUEST, saving: "saved" },
];

const NOTES: NoteItem[] = [
  {
    id: "m1",
    kind: "marker",
    author: { id: "p_rosa", name: "Rosa Diaz", colorIndex: 2 },
    time: "12:01",
  },
  {
    id: "n1",
    kind: "note",
    author: { id: "p_rosa", name: "Rosa Diaz", colorIndex: 2 },
    text: "Jon's mic drops out here.",
    time: "12:02",
    visibility: "everyone",
  },
  {
    id: "n2",
    kind: "note",
    author: { id: "p_rosa", name: "Rosa Diaz", colorIndex: 2 },
    text: "Lift Jon before the break.",
    time: "12:06",
    visibility: "hosts",
  },
  {
    id: "n3",
    kind: "note",
    author: { id: "p_jon", name: "Jon", colorIndex: 3 },
    text: "My own note, kept for me.",
    time: "12:07",
    visibility: "hosts",
  },
];

const LIVE = { kind: "live", take: 1, clockSec: 724 } as const;
const WAITING = { kind: "waiting", host: "Maya" } as const;

const meta: Meta<typeof RoomView> = {
  title: "Stages/Record/Room",
  component: RoomView,
  tags: ["autodocs"],
  args: {
    seat: "guest",
    title: TITLE,
    people: [HOST, JON_YOU, ANNEKE_GUEST],
    lookingIn: 0,
    phase: LIVE,
    notes: [],
    selfId: "p_jon",
    onSendNote: fn(),
    onInvite: fn(),
    onStartTake: fn(),
    onStopTake: fn(),
    onMute: fn(),
    onComment: fn(),
    onPause: fn(),
    onMore: fn(),
    onLeave: fn(),
  },
  decorators: [
    (Story) => (
      <div style={{ blockSize: "44rem", inlineSize: "100%" }}>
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
          'The Record room for every seat: a 48 px header with the wordmark, the session title and the status pill; the record alert slot (0 or 44 px); the person tile grid with the listener row; the Comments rail, 320 px beside the grid and open by default for a producer; and the dock at the foot. Composed from the merged pieces: RoomTile, ListenerRow, RoomAlert, RoomStatusPill, RecordDock and NotesRail. The page never scrolls in the live phase. The host seat adds the Record button, Invite tiles for the empty seats and the saving line after Stop. The phone form puts the tiles in a square 2x2 grid, a Comments peek line (the latest comment, one line) above the dock, and the Comments rail in a bottom Sheet; a landscape phone puts the tiles in one row with the dock as a vertical bar on the right edge.\n\nComments can be held with a reason (`notesDisabledReason`), the Everyone toggle shows for both host and producer (synced with `guestsSeeNotes`, hidden with `noteVisibility={false}`), a saving phase may carry a `percent` for the upload, tiles key on `RoomPerson.id`, and `page` makes a bare page fill 100dvh.\n\nThe Declined phase (`declined`) dims the tiles to 40% under a light scrim and docks a 72 px peek bar: for a guest "You\'re not being recorded." and Join recording, held with "You can join after this take." until the room is waiting again; for a producer "You\'re not in the room yet. You won\'t be recorded." and Join to listen, never held. The rest of the room goes inert. `statusKnown={false}` leaves the status pill out for a viewer who has no snapshot of the room yet.\n\nWhile `loading`, the header, tiles and dock are placeholders (aria-busy, one screen-reader status line, no pill, rail or Comments sheet, the dock dimmed and inert); `alerts` still shows the slow \"Still connecting…\" with Retry.\n\n**Motion.** None yet. Later: the level ring animates, the new comment settles into the list, and the Declined scrim fades in with `--motion-state`.',
      },
    },
  },
};

export default meta;
type Story = StoryObj<typeof RoomView>;

export const GuestWaiting: Story = {
  args: {
    people: [HOST, JON_YOU],
    phase: WAITING,
  },
};

export const GuestLive: Story = {};

export const GuestLiveMuted: Story = {
  args: {
    muted: true,
    people: [HOST, { ...JON_YOU, muted: true, level: 0.6 }, ANNEKE_GUEST],
  },
};

export const GuestLiveMutedSpeaking: Story = {
  args: {
    muted: true,
    alerts: [{ kind: "muted" }],
    people: [HOST, { ...JON_YOU, muted: true, level: 0.6 }, ANNEKE_GUEST],
  },
};

export const GuestMicLost: Story = {
  args: {
    alerts: [{ kind: "mic-lost", onAction: fn() }],
    people: [HOST, { ...JON_YOU, alert: true, level: 0 }, ANNEKE_GUEST],
  },
};

export const GuestHostOffline: Story = {
  args: {
    people: [
      { ...HOST, connection: "lost", speaking: false, level: 0 },
      JON_YOU,
      ANNEKE_GUEST,
    ],
  },
};

export const GuestPaused: Story = {
  args: {
    phase: { kind: "paused", clockSec: 1230 },
    defaultNotesOpen: true,
    notes: NOTES,
  },
};

export const GuestLiveFourPeople: Story = {
  args: {
    people: [HOST, JON_YOU, ANNEKE_GUEST, JOSS_GUEST, ROSA_PRODUCER],
  },
};

export const GuestSaving: Story = {
  args: {
    phase: { kind: "saving", savedPeople: 1, totalPeople: 3, percent: 64 },
    device: { uploading: true },
  },
};

export const GuestSaved: Story = {
  args: { phase: { kind: "saved" }, people: SAVED_GUESTS, onDone: fn() },
};

export const GuestDisconnected: Story = {
  args: {
    phase: { kind: "reconnecting", paused: false, clockSec: 43 },
    people: [HOST, { ...JON_YOU, connection: "lost" }, ANNEKE_GUEST],
    alerts: [{ kind: "connection-lost" }],
  },
};

export const GuestNotesClosed: Story = {
  args: {
    phase: WAITING,
    defaultNotesOpen: true,
    notesDisabledReason: "Comments open when the take starts.",
  },
};

export const GuestSameName: Story = {
  args: {
    people: [
      HOST,
      { ...JON_YOU, id: "p_1" },
      { ...ANNEKE_GUEST, id: "p_2", person: JON },
      { ...JOSS_GUEST, id: "p_3", person: JON },
    ],
  },
};

export const ProducerWaiting: Story = {
  args: {
    seat: "producer",
    people: [HOST, JON_YOU, ANNEKE_GUEST, ROSA_YOU],
    phase: WAITING,
    selfId: "p_rosa",
  },
};

export const ProducerLive: Story = {
  args: {
    seat: "producer",
    people: [HOST, JON_YOU, ANNEKE_GUEST, ROSA_YOU],
    notes: NOTES,
    selfId: "p_rosa",
  },
};

export const ProducerLeftListener: Story = {
  args: {
    seat: "host",
    people: [MAYA_YOU, ANNEKE_GUEST, ROSA_PRODUCER, PAT_PRODUCER_LEFT],
    selfId: "p_host",
  },
};

const phone = {
  viewerWidth: "phone",
  notes: NOTES,
} as const;

const landscapeFrame = (Story: () => ReactElement) => (
  <div style={{ blockSize: "24rem", inlineSize: "46rem" }}>
    <Story />
  </div>
);

const landscapeParameters = {
  ...viewportStoryParameters,
} as const;

export const LookingInOne: Story = {
  args: {
    seat: "guest",
    people: [HOST, JON_YOU, ROSA_PRODUCER],
    phase: WAITING,
    lookingIn: 1,
  },
};

export const LookingInSeveral: Story = {
  args: { ...LookingInOne.args, seat: "host", lookingIn: 3 },
};

export const LookingInPhone: Story = {
  args: { ...phone, ...LookingInOne.args, lookingIn: 3 },
};

export const GuestWaitingPhone: Story = {
  args: { ...phone, people: [HOST, JON_YOU], phase: WAITING, notes: [] },
};

export const Loading: Story = {
  args: { loading: true, people: [], notes: [] },
};

export const LoadingSlow: Story = {
  args: {
    loading: true,
    people: [],
    notes: [],
    alerts: [{ kind: "connecting", onAction: fn() }],
  },
};

export const LoadingPhone: Story = {
  args: { ...phone, loading: true, people: [], notes: [] },
};

const LONG_TITLE = "Aligned dialogue and the long road";

export const GuestWaitingPhoneLongTitle: Story = {
  args: {
    ...phone,
    title: LONG_TITLE,
    people: [HOST, JON_YOU],
    phase: WAITING,
    notes: [],
  },
};

export const GuestLivePhone: Story = {
  args: {
    ...phone,
    people: [HOST, JON_YOU, ANNEKE_GUEST, ROSA_PRODUCER],
  },
};

export const GuestLivePhoneNotesSheet: Story = {
  args: { ...phone, people: [HOST, JON_YOU, ANNEKE_GUEST] },
  parameters: isolatedStoryParameters,
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    await openDialogByLauncher(canvasElement, {
      launcherName: /^Comments/,
      dialogName: "Comments",
    });
  },
};

export const ProducerPhone: Story = {
  args: {
    ...phone,
    seat: "producer",
    people: [HOST, JON_YOU, ANNEKE_GUEST, ROSA_YOU],
    selfId: "p_rosa",
  },
};

export const GuestLandscape: Story = {
  args: {
    viewerWidth: "phone-landscape",
    notes: NOTES,
    people: [HOST, JON_YOU, ANNEKE_GUEST, JOSS_GUEST],
  },
  parameters: landscapeParameters,
  decorators: [landscapeFrame],
};

export const HostEmpty: Story = {
  args: {
    seat: "host",
    people: [MAYA_YOU],
    phase: { kind: "waiting" },
    selfId: "p_host",
  },
};

export const HostWaitingTwoGuests: Story = {
  args: {
    seat: "host",
    people: [MAYA_YOU, JON_YOU, ANNEKE_GUEST],
    phase: { kind: "waiting" },
    selfId: "p_host",
  },
};

const PROMPT_ONE = {
  text: "Jon hasn't joined and won't be recorded.",
  actionLabel: "Start without Jon",
  onWait: fn(),
  onStartWithout: fn(),
};

export const HostWaitingConsentPending: Story = {
  args: {
    seat: "host",
    people: [MAYA_YOU, JON_JOINING, ANNEKE_GUEST],
    phase: { kind: "waiting" },
    selfId: "p_host",
    startPrompt: { ...PROMPT_ONE, open: false },
  },
};

export const HostStartPromptOneName: Story = {
  args: {
    ...HostWaitingConsentPending.args,
    startPrompt: { ...PROMPT_ONE, open: true },
  },
};

export const HostStartPromptTwoNames: Story = {
  args: {
    ...HostWaitingConsentPending.args,
    people: [MAYA_YOU, JON_JOINING, { ...JON_JOINING, person: ANNEKE }],
    startPrompt: {
      open: true,
      text: "Jon and Anneke de Vries haven't joined and won't be recorded.",
      actionLabel: "Start without Jon and Anneke de Vries",
      onWait: fn(),
      onStartWithout: fn(),
    },
  },
};

export const HostStartPromptPhone: Story = {
  args: { ...HostStartPromptOneName.args, ...phone },
};

export const HostLiveGuestNotInTake: Story = {
  args: {
    seat: "host",
    people: [MAYA_YOU, { ...JON_JOINING, presence: "notInTake" }, ANNEKE_GUEST],
    selfId: "p_host",
  },
};

export const HostCountdown: Story = {
  args: {
    seat: "host",
    people: [MAYA_YOU, JON_YOU, ANNEKE_GUEST],
    phase: { kind: "countdown", secondsLeft: 42 },
    selfId: "p_host",
  },
};

const PRE_ROLL: Extract<RoomPhase, { kind: "preroll" }> = {
  kind: "preroll",
  secondsLeft: 3,
};

export const HostPreRoll: Story = {
  args: {
    seat: "host",
    people: [MAYA_YOU, JON_YOU, ANNEKE_GUEST],
    phase: PRE_ROLL,
    selfId: "p_host",
  },
};

export const GuestPreRoll: Story = {
  args: { people: [HOST, JON_YOU], phase: PRE_ROLL },
};

export const ProducerPreRoll: Story = {
  args: {
    seat: "producer",
    people: [HOST, JON_YOU, ANNEKE_GUEST, ROSA_YOU],
    phase: PRE_ROLL,
    selfId: "p_rosa",
  },
};

export const HostPreRollPhone: Story = {
  args: {
    seat: "host",
    viewerWidth: "phone",
    people: [MAYA_YOU, JON_YOU, ANNEKE_GUEST],
    phase: PRE_ROLL,
    selfId: "p_host",
  },
};

export const HostLive: Story = {
  args: {
    seat: "host",
    people: [MAYA_YOU, JON_YOU, ANNEKE_GUEST, JOSS_GUEST],
    selfId: "p_host",
    unreadNotes: 2,
  },
};

export const HostLiveNotesOpen: Story = {
  args: {
    seat: "host",
    people: [MAYA_YOU, JON_YOU, ANNEKE_GUEST],
    selfId: "p_host",
    defaultNotesOpen: true,
    notes: NOTES,
  },
};

export const HostEmbedded: Story = {
  args: {
    seat: "host",
    embedded: true,
    people: [MAYA_YOU, JON_YOU, ANNEKE_GUEST],
    selfId: "p_host",
    defaultNotesOpen: true,
    notes: NOTES,
    takes: <p className="sys-takes-empty">Takes list goes here.</p>,
  },
  parameters: {
    docs: {
      description: {
        story:
          "Inside the stage shell, which supplies the header, the h1, the main landmark and the footer: the status pill sits in a slim bar, the grid is a labelled region and the rail pairs Comments with a Takes tab.",
      },
    },
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);

    await userEvent.click(canvas.getByRole("tab", { name: "Takes" }));
  },
};

const hostEndRoom: Partial<RoomViewProps> = {
  seat: "host",
  embedded: true,
  people: [MAYA_YOU, JON_YOU, ANNEKE_GUEST],
  selfId: "p_host",
  sessionName: "Session 3",
  notes: NOTES,
  takes: <p className="sys-takes-empty">Takes list goes here.</p>,
};

export const HostEndRoom: Story = {
  args: {
    ...hostEndRoom,
    endRoom: { busy: false, onEnd: fn() },
  },
  parameters: {
    docs: {
      description: {
        story:
          "End room is the embedded header's rightmost item, after the status pill, in the danger style and away from the dock's Record button.",
      },
    },
  },
};

export const HostEndRoomSaving: Story = {
  args: {
    ...hostEndRoom,
    endRoom: { busy: true, onEnd: fn(), onCancel: fn() },
  },
  parameters: {
    docs: {
      description: {
        story:
          'While the take stops and saves, the button gives way to "Saving the take..." with a separate Cancel that leaves the room open.',
      },
    },
  },
};

export const HostEndRoomFailed: Story = {
  args: {
    ...hostEndRoom,
    alertsInFrame: false,
    alerts: [
      {
        kind: "generic",
        message: "Couldn't stop the take. The room is still open.",
        onAction: fn(),
      },
    ],
    endRoom: { busy: false, onEnd: fn() },
  },
  parameters: {
    docs: {
      description: {
        story:
          "A failed end keeps the room open and says why in the alert slot; End room is armed again.",
      },
    },
  },
};

export const HostEndRoomPhone: Story = {
  args: {
    ...phone,
    ...hostEndRoom,
    endRoom: { busy: false, onEnd: fn() },
  },
  parameters: {
    docs: {
      description: {
        story:
          "At 360 px End room takes its own right-aligned row under the name, target and status pill, at least 44 px tall.",
      },
    },
  },
};

export const HostEndRoomShortPhone: Story = {
  args: {
    ...phone,
    ...hostEndRoom,
    endRoom: { busy: false, onEnd: fn() },
    collapseNotesInTake: true,
    defaultNotesOpen: true,
  },
  parameters: {
    docs: {
      description: {
        story:
          "On a phone 30rem tall or less the host's Comments sheet starts closed in every phase, so End room stays reachable. The rule reads the real window height, so this canvas shows it only in a short window.",
      },
    },
  },
};

export const HostEmbeddedPhoneWideTarget: Story = {
  args: {
    ...phone,
    seat: "host",
    embedded: true,
    people: [MAYA_YOU, JON_YOU],
    selfId: "p_host",
    sessionName: "Session 3",
    target: (
      <SessionTargetChip
        target={{ kind: "replace", fromSec: 724, toSec: 1049 }}
        session="Session 3"
      />
    ),
    takes: <p className="sys-takes-empty">Takes list goes here.</p>,
  },
  parameters: {
    docs: {
      description: {
        story:
          'The embedded header at 360 px with the widest target, "Replaces 12:04-17:29". The session label keeps a readable width and the chip drops to its own row beside the status pill instead of squeezing the label to a few pixels.',
      },
    },
  },
};

export const HostPaused: Story = {
  args: {
    seat: "host",
    people: [MAYA_YOU, JON_YOU, ANNEKE_GUEST],
    phase: { kind: "paused", clockSec: 1230 },
    selfId: "p_host",
  },
};

export const HostSaving: Story = {
  args: {
    seat: "host",
    people: [
      { ...MAYA_YOU, saving: "saved" },
      { ...JON_YOU, saving: { done: 10, total: 10 } },
      ANNEKE_SAVING(4),
    ],
    phase: { kind: "saving", savedPeople: 1, totalPeople: 3 },
    selfId: "p_host",
  },
};

export const HostSaved: Story = {
  args: {
    seat: "host",
    people: [{ ...MAYA_YOU, saving: "saved" }, ...SAVED_GUESTS],
    phase: { kind: "saved" },
    selfId: "p_host",
  },
};

export const HostSolo: Story = {
  args: {
    seat: "host",
    people: [MAYA_YOU],
    selfId: "p_host",
    onInvite: undefined,
  },
};

export const HostPhone: Story = {
  args: {
    ...phone,
    seat: "host",
    people: [MAYA_YOU, JON_YOU],
    phase: { kind: "waiting" },
    selfId: "p_host",
    notes: [],
  },
};

export const HostPhoneLive: Story = {
  args: {
    ...phone,
    seat: "host",
    people: [MAYA_YOU, JON_YOU, ANNEKE_GUEST, JOSS_GUEST],
    selfId: "p_host",
  },
};

function seenUpTo(ids: string[]): UnreadStore {
  const store = new UnreadStore();
  store.seed(NOTES.filter((item) => ids.includes(item.id)));
  return store;
}

export const HostPhoneLiveUnread: Story = {
  args: {
    ...phone,
    seat: "host",
    people: [MAYA_YOU, JON_YOU],
    selfId: "p_host",
    defaultNotesOpen: true,
    collapseNotesInTake: true,
    unreadStore: seenUpTo(["m1", "n1"]),
  },
  parameters: isolatedStoryParameters,
};

export const HostPhoneNotesSheet: Story = {
  args: {
    ...phone,
    seat: "host",
    people: [MAYA_YOU, JON_YOU],
    selfId: "p_host",
  },
  parameters: isolatedStoryParameters,
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const peek = canvasElement.querySelector<HTMLElement>(
      ".sys-room-view-peek",
    );
    await userEvent.click(peek as HTMLElement);
    await within(document.body).findByRole("dialog", { name: "Comments" });
  },
};

export const HostLandscape: Story = {
  args: {
    seat: "host",
    viewerWidth: "phone-landscape",
    notes: NOTES,
    people: [MAYA_YOU, JON_YOU, ANNEKE_GUEST],
    selfId: "p_host",
  },
  parameters: landscapeParameters,
  decorators: [landscapeFrame],
};

/** The room's box on a short landscape phone: the frame body at 568x275 or 700x275 (the 320 px phone, folded frame). */
const hostLandscapeFrame = (rem: number) => (Story: () => ReactElement) => (
  <div style={{ blockSize: "17.1875rem", inlineSize: `${rem}rem` }}>
    <Story />
  </div>
);

const hostLandscapeArgs: Partial<RoomViewProps> = {
  seat: "host",
  embedded: true,
  viewerWidth: "phone-landscape",
  people: [MAYA_YOU, JON_YOU, ANNEKE_GUEST],
  selfId: "p_host",
  sessionName: "Session 3",
  notes: [],
  defaultNotesOpen: true,
  collapseNotesInTake: true,
  endRoom: { busy: false, onEnd: fn() },
  takes: <p className="sys-takes-empty">Takes list goes here.</p>,
};

const hostLandscapeParameters = {
  ...viewportStoryParameters,
} as const;

type HostLandscapeKind = Pick<
  Story,
  "args" | "parameters" | "decorators" | "tags"
>;

function hostLandscape(
  rem: number,
  args: Partial<RoomViewProps>,
  description: string,
): HostLandscapeKind {
  return {
    args: { ...hostLandscapeArgs, ...args },
    decorators: [hostLandscapeFrame(rem)],
    parameters: {
      ...hostLandscapeParameters,
      docs: { description: { story: description } },
    },
  };
}

const RAIL_NOTE =
  "The embedded host on a short landscape phone: a header of one row when its parts fit (a second row when they do not), four tiles sized by the height left, the Comments peek under them and a 2x3 rail on the right edge (Mute, Record and Pause or Stop on the thumb side; More and Comment beside them). The tab bar has folded into the header's Stage menu.";

export const HostLandscapeEmbeddedIdle: Story = hostLandscape(
  35.5,
  { phase: WAITING },
  `${RAIL_NOTE} Idle at 568 px wide: Record, Mute and More.`,
);

export const HostLandscapeEmbeddedLive: Story = hostLandscape(
  35.5,
  { phase: LIVE },
  `${RAIL_NOTE} Live: Stop take (hold), Pause, Comment, Mute and More.`,
);

export const HostLandscapeEmbeddedLiveWide: Story = hostLandscape(
  43.75,
  { phase: LIVE },
  "The same room at 700 px wide: the tiles widen, the rail keeps its size.",
);

export const HostLandscapeEmbeddedPaused: Story = hostLandscape(
  35.5,
  { phase: { kind: "paused", clockSec: 1230 } },
  `${RAIL_NOTE} Paused: Resume on the disc and Stop take beside Comment.`,
);

export const HostLandscapeEmbeddedSaving: Story = hostLandscape(
  35.5,
  {
    phase: { kind: "saving", savedPeople: 1, totalPeople: 3 },
    people: [
      { ...MAYA_YOU, saving: "saved" },
      { ...JON_YOU, saving: { done: 10, total: 10 } },
      ANNEKE_SAVING(4),
    ],
  },
  `${RAIL_NOTE} Saving after Stop: the rail keeps the status line and More.`,
);

export const HostLandscapeEmbeddedSaved: Story = hostLandscape(
  35.5,
  {
    phase: { kind: "saved" },
    people: [{ ...MAYA_YOU, saving: "saved" }, ...SAVED_GUESTS],
  },
  `${RAIL_NOTE} Saved: Record for another take, and End room in the header.`,
);

export const HostLandscapeEmbeddedLongLockedChip: Story = hostLandscape(
  35.5,
  {
    phase: LIVE,
    sessionName: "Session 3: the long road to the aligned dialogue",
    target: (
      <SessionTargetChip
        locked
        target={{ kind: "replace", fromSec: 724, toSec: 1049 }}
        session="Session 3"
      />
    ),
  },
  "The widest header: a long session name and a locked Replace chip. The name and the chip ellipsize first, so the status pill and End room stay whole on the one row.",
);

export const HostLandscapeEmbeddedReasonLongName: Story = {
  ...hostLandscape(
    35.5,
    {
      phase: WAITING,
      recordDisabledReason:
        "Waiting for Alexandria Bartholomew-Featherstonehaugh to allow the microphone",
    },
    "Record's reason, printed above the rail's controls with a long guest name. It wraps inside the rail and the controls stay reachable.",
  ),
};

const DECLINED_JON: RoomPerson = { ...JON_YOU, presence: "declined" };

export const GuestDeclinedDuringTake: Story = {
  args: {
    people: [HOST, DECLINED_JON, ANNEKE_GUEST],
    declined: { onJoin: fn() },
  },
};

export const GuestDeclinedCanRejoin: Story = {
  args: {
    people: [HOST, DECLINED_JON, ANNEKE_GUEST],
    phase: WAITING,
    declined: { onJoin: fn() },
  },
};

export const ProducerNotNow: Story = {
  args: {
    seat: "producer",
    people: [HOST, JON_YOU, ANNEKE_GUEST],
    selfId: "p_rosa",
    declined: { onJoin: fn() },
  },
};

export const ProducerNotNowPhone: Story = {
  args: {
    seat: "producer",
    viewerWidth: "phone",
    people: [HOST, JON_YOU, ANNEKE_GUEST],
    selfId: "p_rosa",
    notes: NOTES,
    declined: { onJoin: fn() },
  },
};

export const GuestDeclinedPhone: Story = {
  args: {
    viewerWidth: "phone",
    people: [HOST, DECLINED_JON, ANNEKE_GUEST],
    notes: NOTES,
    declined: { onJoin: fn() },
  },
};
