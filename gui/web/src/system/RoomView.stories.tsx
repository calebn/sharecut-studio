import type { Meta, StoryObj } from "@storybook/react-vite";
import type { ReactElement } from "react";
import { expect, fn, userEvent, within } from "storybook/test";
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

const dockNames = (root: HTMLElement) =>
  within(root.querySelector<HTMLElement>(".sys-dock") ?? root)
    .getAllByRole("button")
    .map((button) => button.getAttribute("aria-label"));

const tileCount = (root: HTMLElement) =>
  root.querySelectorAll(".sys-room-tile").length;

const alertRows = (root: HTMLElement) =>
  root.querySelectorAll(".sys-room-alert-live .sys-status").length;

export const GuestWaiting: Story = {
  args: {
    people: [HOST, JON_YOU],
    phase: WAITING,
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getByText("Waiting for Maya to start"),
    ).toBeInTheDocument();
    await expect(tileCount(canvasElement)).toBe(2);
    await expect(dockNames(canvasElement)).toEqual([
      "Mute",
      "Comments",
      "Leave room",
    ]);
    await expect(alertRows(canvasElement)).toBe(0);
  },
};

export const GuestLive: Story = {
  play: async ({ canvasElement }) => {
    await expect(
      within(canvasElement).getByText("12:04 · Take 1"),
    ).toBeInTheDocument();
    await expect(tileCount(canvasElement)).toBe(3);
    await expect(dockNames(canvasElement)).toEqual([
      "Mute",
      "Comment",
      "Comments",
      "Leave room",
    ]);
    await expect(alertRows(canvasElement)).toBe(0);
  },
};

export const GuestLiveMuted: Story = {
  args: {
    muted: true,
    people: [HOST, { ...JON_YOU, muted: true, level: 0.6 }, ANNEKE_GUEST],
  },
  play: async ({ canvasElement }) => {
    await expect(dockNames(canvasElement)).toEqual([
      "Unmute",
      "Comment",
      "Comments",
      "Leave room",
    ]);
    await expect(
      within(canvasElement).getByRole("group", { name: /Jon, you, muted/ }),
    ).toBeInTheDocument();
  },
};

export const GuestLiveMutedSpeaking: Story = {
  args: {
    muted: true,
    alerts: [{ kind: "muted" }],
    people: [HOST, { ...JON_YOU, muted: true, level: 0.6 }, ANNEKE_GUEST],
  },
  play: async ({ canvasElement }) => {
    await expect(alertRows(canvasElement)).toBe(1);
    await expect(
      within(canvasElement).getByText("You're muted."),
    ).toBeInTheDocument();
  },
};

export const GuestMicLost: Story = {
  args: {
    alerts: [{ kind: "mic-lost", onAction: fn() }],
    people: [HOST, { ...JON_YOU, alert: true, level: 0 }, ANNEKE_GUEST],
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByText("Your mic stopped.")).toBeInTheDocument();
    await expect(
      canvas.getByRole("button", { name: "Reconnect mic" }),
    ).toBeInTheDocument();
    await expect(alertRows(canvasElement)).toBe(1);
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
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getByText(
        "Maya Okafor dropped. You're still recording on this device.",
      ),
    ).toBeInTheDocument();
    await expect(canvas.getByText("Reconnecting…")).toBeInTheDocument();
    await expect(alertRows(canvasElement)).toBe(1);
  },
};

export const GuestPaused: Story = {
  args: {
    phase: { kind: "paused", clockSec: 1230 },
    defaultNotesOpen: true,
    notes: NOTES,
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByText("Paused · 20:30")).toBeInTheDocument();
    await expect(
      canvas.getByText("Paused. Comments land at the pause."),
    ).toBeInTheDocument();
    await expect(dockNames(canvasElement)).toEqual([
      "Mute",
      "Comment",
      "Comments",
      "Leave room",
    ]);
  },
};

export const GuestLiveFourPeople: Story = {
  args: {
    people: [HOST, JON_YOU, ANNEKE_GUEST, JOSS_GUEST, ROSA_PRODUCER],
  },
  play: async ({ canvasElement }) => {
    await expect(tileCount(canvasElement)).toBe(4);
    await expect(
      within(canvasElement).getByText("Rosa Diaz, listening"),
    ).toBeInTheDocument();
  },
};

export const GuestSaving: Story = {
  args: {
    phase: { kind: "saving", savedPeople: 1, totalPeople: 3, percent: 64 },
    device: { uploading: true },
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByText("Saving · 64%")).toBeInTheDocument();
    await expect(
      canvas.getByText("Saving · 64% · keep this page open"),
    ).toBeInTheDocument();
    await expect(
      canvas.getByRole("button", { name: "Leave room" }),
    ).toHaveAttribute("aria-disabled", "true");
  },
};

export const GuestSaved: Story = {
  args: { phase: { kind: "saved" }, people: SAVED_GUESTS, onDone: fn() },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getByText("Saved to project. You can close this page."),
    ).toBeInTheDocument();
    await expect(
      canvas.getByRole("button", { name: "Done" }),
    ).toBeInTheDocument();
    await expect(
      canvas.queryByRole("button", { name: "Leave room" }),
    ).toBeNull();
  },
};

export const GuestDisconnected: Story = {
  args: {
    phase: { kind: "reconnecting", paused: false, clockSec: 43 },
    people: [HOST, { ...JON_YOU, connection: "lost" }, ANNEKE_GUEST],
    alerts: [{ kind: "connection-lost" }],
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByText("0:43 · Reconnecting…")).toBeInTheDocument();
    await expect(
      canvas.getByText(
        "Lost connection to the room. You're still recording on this device.",
      ),
    ).toBeInTheDocument();
    await expect(canvas.queryByText(/dropped/)).toBeNull();
  },
};

export const GuestNotesClosed: Story = {
  args: {
    phase: WAITING,
    defaultNotesOpen: true,
    notesDisabledReason: "Comments open when the take starts.",
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByLabelText("Add a comment")).toBeDisabled();
    await expect(
      canvas.getByText("Comments open when the take starts."),
    ).toBeVisible();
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
  play: async ({ canvasElement }) => {
    await expect(tileCount(canvasElement)).toBe(4);
  },
};

export const ProducerWaiting: Story = {
  args: {
    seat: "producer",
    people: [HOST, JON_YOU, ANNEKE_GUEST, ROSA_YOU],
    phase: WAITING,
    selfId: "p_rosa",
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByText("You, listening")).toBeInTheDocument();
    await expect(
      canvas.getByText("No comments yet. Comments pin to the recording time."),
    ).toBeInTheDocument();
    await expect(tileCount(canvasElement)).toBe(3);
    await expect(dockNames(canvasElement)).toEqual(["Comments", "Leave room"]);
  },
};

export const ProducerLive: Story = {
  args: {
    seat: "producer",
    people: [HOST, JON_YOU, ANNEKE_GUEST, ROSA_YOU],
    notes: NOTES,
    selfId: "p_rosa",
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByText("12:04 · Take 1")).toBeInTheDocument();
    await expect(
      canvas.getByText("Jon's mic drops out here."),
    ).toBeInTheDocument();
    await expect(
      canvas.getByRole("button", { name: "Everyone" }),
    ).toBeInTheDocument();
    await expect(dockNames(canvasElement)).toEqual([
      "Comment",
      "Comments",
      "Leave room",
    ]);
  },
};

export const ProducerLeftListener: Story = {
  args: {
    seat: "host",
    people: [MAYA_YOU, ANNEKE_GUEST, ROSA_PRODUCER, PAT_PRODUCER_LEFT],
    selfId: "p_host",
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const row = canvas.getByRole("list", { name: "Listening" });
    await expect(within(row).getAllByRole("listitem")).toHaveLength(1);
    await expect(canvas.getByText("Rosa Diaz, listening")).toBeInTheDocument();
    await expect(canvas.queryByText("Pat Lee, listening")).toBeNull();
    await expect(canvas.queryByRole("group", { name: /^Pat Lee/ })).toBeNull();
    await expect(canvas.queryByText("Left")).toBeNull();
  },
};

const hostDock = (root: HTMLElement) =>
  dockNames(root).filter((name) => !name?.startsWith("Comments"));

const peekText = (root: HTMLElement) =>
  root.querySelector(".sys-room-view-peek")?.textContent ?? "";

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
  wideOnlyReason:
    "The landscape phone layout needs more than 360 px of width for four tiles beside the dock bar.",
} as const;

export const LookingInOne: Story = {
  args: {
    seat: "guest",
    people: [HOST, JON_YOU, ROSA_PRODUCER],
    phase: WAITING,
    lookingIn: 1,
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getByText("Someone with the producer link is looking in"),
    ).toBeVisible();
  },
};

export const LookingInSeveral: Story = {
  args: { ...LookingInOne.args, seat: "host", lookingIn: 3 },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getByText("3 people with the producer link are looking in"),
    ).toBeVisible();
  },
};

export const LookingInPhone: Story = {
  args: { ...phone, ...LookingInOne.args, lookingIn: 3 },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getByText("3 people with the producer link are looking in"),
    ).toBeVisible();
  },
};

export const GuestWaitingPhone: Story = {
  args: { ...phone, people: [HOST, JON_YOU], phase: WAITING, notes: [] },
  play: async ({ canvasElement }) => {
    await expect(tileCount(canvasElement)).toBe(2);
    await expect(peekText(canvasElement)).toContain("No comments yet");
    await expect(dockNames(canvasElement)).toEqual(["Mute", "Leave room"]);
  },
};

const skeletonTiles = (root: HTMLElement) =>
  root.querySelectorAll(".sys-room-tile--skeleton").length;

export const Loading: Story = {
  args: { loading: true, people: [], notes: [] },
  play: async ({ canvasElement }) => {
    await expect(skeletonTiles(canvasElement)).toBe(4);
    await expect(canvasElement.querySelector("[aria-busy]")).not.toBeNull();
    await expect(alertRows(canvasElement)).toBe(0);
    await expect(
      canvasElement.querySelector(".sys-room-view-dock"),
    ).toHaveAttribute("inert");
    await expect(
      within(canvasElement).queryByText(/Loading/),
    ).not.toBeInTheDocument();
  },
};

export const LoadingSlow: Story = {
  args: {
    loading: true,
    people: [],
    notes: [],
    alerts: [{ kind: "connecting", onAction: fn() }],
  },
  play: async ({ canvasElement, args }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByText("Still connecting…")).toBeInTheDocument();
    await userEvent.click(canvas.getByRole("button", { name: "Retry" }));
    await expect(args.alerts?.[0]?.onAction).toHaveBeenCalledOnce();
  },
};

export const LoadingPhone: Story = {
  args: { ...phone, loading: true, people: [], notes: [] },
  play: async ({ canvasElement }) => {
    await expect(skeletonTiles(canvasElement)).toBe(4);
    await expect(canvasElement.querySelector(".sys-room-view-peek")).toBeNull();
  },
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
  play: async ({ canvasElement }) => {
    const title = within(canvasElement).getByRole("heading", { level: 1 });
    await expect(title).toHaveTextContent(LONG_TITLE);
    await expect(title.scrollHeight).toBeLessThanOrEqual(
      title.clientHeight + 1,
    );
  },
};

export const GuestLivePhone: Story = {
  args: {
    ...phone,
    people: [HOST, JON_YOU, ANNEKE_GUEST, ROSA_PRODUCER],
  },
  play: async ({ canvasElement }) => {
    await expect(tileCount(canvasElement)).toBe(3);
    await expect(canvasElement.querySelector(".sys-room-view-rail")).toBeNull();
    await expect(peekText(canvasElement)).toContain(
      "Jon: My own note, kept for me.",
    );
    await expect(dockNames(canvasElement)).toEqual([
      "Mute",
      "Comment",
      "Leave room",
    ]);
  },
};

export const GuestLivePhoneNotesSheet: Story = {
  args: { ...phone, people: [HOST, JON_YOU, ANNEKE_GUEST] },
  parameters: isolatedStoryParameters,
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await openDialogByLauncher(canvasElement, {
      launcherName: /^Comments/,
      dialogName: "Comments",
    });
    await expect(
      within(dialog).getByText("Jon's mic drops out here."),
    ).toBeVisible();
    await expect(
      within(dialog).getAllByRole("button", { name: "Post" }),
    ).toHaveLength(1);
  },
};

export const ProducerPhone: Story = {
  args: {
    ...phone,
    seat: "producer",
    people: [HOST, JON_YOU, ANNEKE_GUEST, ROSA_YOU],
    selfId: "p_rosa",
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByText("You, listening")).toBeInTheDocument();
    await expect(tileCount(canvasElement)).toBe(3);
    await expect(peekText(canvasElement)).toContain(
      "Jon: My own note, kept for me.",
    );
    await expect(dockNames(canvasElement)).toEqual(["Comment", "Leave room"]);
  },
};

export const GuestLandscape: Story = {
  args: {
    viewerWidth: "phone-landscape",
    notes: NOTES,
    people: [HOST, JON_YOU, ANNEKE_GUEST, JOSS_GUEST],
  },
  tags: ["wide-only"],
  parameters: landscapeParameters,
  decorators: [landscapeFrame],
  play: async ({ canvasElement }) => {
    await expect(tileCount(canvasElement)).toBe(4);
    await expect(canvasElement.querySelector(".sys-room-view-peek")).toBeNull();
    await expect(dockNames(canvasElement)).toEqual([
      "Mute",
      "Comment",
      "Comments",
      "Leave room",
    ]);
  },
};

export const HostEmpty: Story = {
  args: {
    seat: "host",
    people: [MAYA_YOU],
    phase: { kind: "waiting" },
    selfId: "p_host",
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getAllByRole("button", { name: "Invite" }),
    ).toHaveLength(3);
    await expect(tileCount(canvasElement)).toBe(4);
    await expect(canvas.getByRole("button", { name: "Record" })).toBeEnabled();
    await expect(hostDock(canvasElement)).toEqual(["Mute", "Record", "More"]);
  },
};

export const HostWaitingTwoGuests: Story = {
  args: {
    seat: "host",
    people: [MAYA_YOU, JON_YOU, ANNEKE_GUEST],
    phase: { kind: "waiting" },
    selfId: "p_host",
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getAllByRole("button", { name: "Invite" }),
    ).toHaveLength(1);
    await expect(canvas.getByRole("button", { name: "Record" })).toBeEnabled();
    await expect(
      canvas.queryByRole("button", { name: "Comment" }),
    ).not.toBeInTheDocument();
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
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByText("Joining…")).toBeInTheDocument();
    const record = canvas.getByRole("button", { name: "Record" });
    await expect(record).toBeEnabled();
    await expect(record).toHaveAccessibleDescription(PROMPT_ONE.text);
  },
};

export const HostStartPromptOneName: Story = {
  args: {
    ...HostWaitingConsentPending.args,
    startPrompt: { ...PROMPT_ONE, open: true },
  },
  play: async ({ canvasElement }) => {
    const group = within(canvasElement).getByRole("group", {
      name: PROMPT_ONE.text,
    });
    await expect(
      within(group).getByRole("button", { name: "Wait" }),
    ).toHaveFocus();
    await expect(
      within(group).getByRole("button", { name: "Start without Jon" }),
    ).toBeEnabled();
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
  play: async ({ canvasElement }) => {
    await expect(
      within(canvasElement).getByRole("button", {
        name: "Start without Jon and Anneke de Vries",
      }),
    ).toBeEnabled();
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
  play: async ({ canvasElement }) => {
    await expect(
      within(canvasElement).getByText("Not in this take yet"),
    ).toBeInTheDocument();
  },
};

export const HostCountdown: Story = {
  args: {
    seat: "host",
    people: [MAYA_YOU, JON_YOU, ANNEKE_GUEST],
    phase: { kind: "countdown", secondsLeft: 42 },
    selfId: "p_host",
  },
  play: async ({ canvasElement }) => {
    await expect(
      within(canvasElement).getByText("Stay quiet · 0:42"),
    ).toBeInTheDocument();
  },
};

const PRE_ROLL: Extract<RoomPhase, { kind: "preroll" }> = {
  kind: "preroll",
  secondsLeft: 3,
};

/** The numeral over every tile and the pill read the same in every seat. */
const preRollPlay: Story["play"] = async ({ canvasElement }) => {
  await expect(
    within(canvasElement).getByText("Quiet please · 3"),
  ).toBeInTheDocument();
  const numerals = [...canvasElement.querySelectorAll(".sys-room-numeral")];
  await expect(numerals.length).toBe(
    tileCount(canvasElement) - inviteSlots(canvasElement),
  );
  for (const numeral of numerals) {
    await expect(numeral).toHaveAttribute("aria-hidden", "true");
  }
};

const inviteSlots = (root: HTMLElement) =>
  root.querySelectorAll(".sys-room-tile--placeholder").length;

export const HostPreRoll: Story = {
  args: {
    seat: "host",
    people: [MAYA_YOU, JON_YOU, ANNEKE_GUEST],
    phase: PRE_ROLL,
    selfId: "p_host",
  },
  play: async (context) => {
    await preRollPlay?.(context);
    await expect(
      within(context.canvasElement).getByRole("button", {
        name: "Start now, 3",
      }),
    ).toBeInTheDocument();
  },
};

export const GuestPreRoll: Story = {
  args: { people: [HOST, JON_YOU], phase: PRE_ROLL },
  play: preRollPlay,
};

export const ProducerPreRoll: Story = {
  args: {
    seat: "producer",
    people: [HOST, JON_YOU, ANNEKE_GUEST, ROSA_YOU],
    phase: PRE_ROLL,
    selfId: "p_rosa",
  },
  play: preRollPlay,
};

export const HostPreRollPhone: Story = {
  args: {
    seat: "host",
    viewerWidth: "phone",
    people: [MAYA_YOU, JON_YOU, ANNEKE_GUEST],
    phase: PRE_ROLL,
    selfId: "p_host",
  },
  play: preRollPlay,
};

export const HostLive: Story = {
  args: {
    seat: "host",
    people: [MAYA_YOU, JON_YOU, ANNEKE_GUEST, JOSS_GUEST],
    selfId: "p_host",
    unreadNotes: 2,
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByText("12:04 · Take 1")).toBeInTheDocument();
    await expect(
      canvas.queryByRole("button", { name: "Invite" }),
    ).not.toBeInTheDocument();
    await expect(hostDock(canvasElement)).toEqual([
      "Mute",
      "Comment",
      "Stop take",
      "Pause take",
      "More",
    ]);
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
  play: async ({ canvasElement }) => {
    await expect(
      within(canvasElement).getByText("Lift Jon before the break."),
    ).toBeInTheDocument();
    await expect(
      within(canvasElement).getByRole("button", { name: "Everyone" }),
    ).toBeInTheDocument();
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
    await expect(
      canvas.queryByRole("heading", { level: 1 }),
    ).not.toBeInTheDocument();
    await expect(canvas.queryByRole("main")).not.toBeInTheDocument();
    await userEvent.click(canvas.getByRole("tab", { name: "Takes" }));
    await expect(canvas.getByText("Takes list goes here.")).toBeVisible();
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
  play: async ({ canvasElement, args }) => {
    const canvas = within(canvasElement);
    await userEvent.click(canvas.getByRole("button", { name: "End room" }));
    await expect(args.endRoom?.onEnd).toHaveBeenCalledTimes(1);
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
  play: async ({ canvasElement, args }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByText("Saving the take...")).toBeVisible();
    await expect(
      canvas.queryByRole("button", { name: "End room" }),
    ).not.toBeInTheDocument();
    await userEvent.click(
      canvas.getByRole("button", { name: "Cancel ending the room" }),
    );
    await expect(args.endRoom?.onCancel).toHaveBeenCalledTimes(1);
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
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getByText("Couldn't stop the take. The room is still open."),
    ).toBeInTheDocument();
    await expect(
      canvas.getByRole("button", { name: "End room" }),
    ).toBeEnabled();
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
  play: async ({ canvasElement }) => {
    const button = within(canvasElement).getByRole("button", {
      name: "End room",
    });
    // The 44 px row is measured in the browser (e2e/record-end-room.spec.ts); here the phone layout is on.
    await expect(button.closest(".sys-room-view")).toHaveAttribute(
      "data-width",
      "phone",
    );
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
  play: async ({ canvasElement }) => {
    await expect(
      within(canvasElement).getByRole("button", { name: "End room" }),
    ).toBeVisible();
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
  play: async ({ canvasElement }) => {
    const label = canvasElement.querySelector<HTMLElement>(
      ".sys-room-view-session",
    );
    await expect(label).not.toBeNull();
    await expect(label?.textContent).toBe("Session 3");
    // Not cut: the whole label is on screen.
    await expect(label?.scrollWidth).toBeLessThanOrEqual(
      (label?.clientWidth ?? 0) + 1,
    );
  },
};

export const HostPaused: Story = {
  args: {
    seat: "host",
    people: [MAYA_YOU, JON_YOU, ANNEKE_GUEST],
    phase: { kind: "paused", clockSec: 1230 },
    selfId: "p_host",
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByText("Paused · 20:30")).toBeInTheDocument();
    await expect(
      canvas.getByRole("button", { name: "Resume recording" }),
    ).toBeInTheDocument();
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
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByText("Saving · 1 of 3")).toBeInTheDocument();
    await expect(
      canvas.getByText("Saving · 1 of 3 · keep this page open"),
    ).toBeInTheDocument();
    await expect(
      canvas.queryByRole("button", { name: "Record" }),
    ).not.toBeInTheDocument();
  },
};

export const HostSaved: Story = {
  args: {
    seat: "host",
    people: [{ ...MAYA_YOU, saving: "saved" }, ...SAVED_GUESTS],
    phase: { kind: "saved" },
    selfId: "p_host",
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getAllByText("Saved").length).toBeGreaterThan(0);
    await expect(canvas.getByRole("button", { name: "Record" })).toBeEnabled();
  },
};

export const HostSolo: Story = {
  args: {
    seat: "host",
    people: [MAYA_YOU],
    selfId: "p_host",
    onInvite: undefined,
  },
  play: async ({ canvasElement }) => {
    await expect(tileCount(canvasElement)).toBe(1);
    await expect(
      within(canvasElement).queryByRole("button", { name: "Invite" }),
    ).not.toBeInTheDocument();
    await expect(hostDock(canvasElement)).toContain("Stop take");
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
  play: async ({ canvasElement }) => {
    await expect(tileCount(canvasElement)).toBe(4);
    await expect(
      within(canvasElement).getAllByRole("button", { name: "Invite" }),
    ).toHaveLength(2);
    await expect(hostDock(canvasElement)).toEqual(["Mute", "Record", "More"]);
  },
};

export const HostPhoneLive: Story = {
  args: {
    ...phone,
    seat: "host",
    people: [MAYA_YOU, JON_YOU, ANNEKE_GUEST, JOSS_GUEST],
    selfId: "p_host",
  },
  play: async ({ canvasElement }) => {
    await expect(tileCount(canvasElement)).toBe(4);
    await expect(peekText(canvasElement)).toContain(
      "Jon: My own note, kept for me.",
    );
    await expect(hostDock(canvasElement)).toEqual([
      "Mute",
      "Comment",
      "Stop take",
      "Pause take",
      "More",
    ]);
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
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const peek = canvasElement.querySelector<HTMLElement>(
      ".sys-room-view-peek",
    );
    await expect(peek).not.toBeNull();
    await expect(peek).toHaveAttribute("aria-expanded", "false");
    await expect(peek).toHaveAccessibleName(/2 ?unread$/);
    await expect(
      peek?.querySelector(".sys-dock-badge--inline"),
    ).toHaveTextContent("2");
    await expect(within(document.body).queryByRole("dialog")).toBeNull();
  },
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
    await expect(peek).not.toBeNull();
    await userEvent.click(peek as HTMLElement);
    const dialog = await within(document.body).findByRole("dialog", {
      name: "Comments",
    });
    await expect(
      within(dialog).getByRole("button", { name: "Everyone" }),
    ).toBeInTheDocument();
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
  tags: ["wide-only"],
  parameters: landscapeParameters,
  decorators: [landscapeFrame],
  play: async ({ canvasElement }) => {
    await expect(tileCount(canvasElement)).toBe(4);
    await expect(
      within(canvasElement).getByRole("button", { name: "Comments" }),
    ).toBeInTheDocument();
  },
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
  wideOnlyReason:
    "The landscape phone layout needs more than 360 px of width for four tiles beside the rail.",
} as const;

/** The rail's controls by slot. The dock's Comments button ("notes") is in the DOM but hidden by CSS: the peek is the door. */
const railSlots = (root: HTMLElement) =>
  [...root.querySelectorAll(".sys-dock [data-slot]")]
    .map((el) => el.getAttribute("data-slot") ?? "")
    .filter((slot) => slot !== "notes");

type HostLandscapeKind = Pick<
  Story,
  "args" | "play" | "parameters" | "decorators" | "tags"
>;

function hostLandscape(
  rem: number,
  args: Partial<RoomViewProps>,
  slots: string[],
  description: string,
): HostLandscapeKind {
  return {
    args: { ...hostLandscapeArgs, ...args },
    tags: ["wide-only"],
    decorators: [hostLandscapeFrame(rem)],
    parameters: {
      ...hostLandscapeParameters,
      docs: { description: { story: description } },
    },
    play: async ({ canvasElement }) => {
      await expect(tileCount(canvasElement)).toBe(4);
      await expect(peekText(canvasElement)).toContain("Comments");
      await expect([...railSlots(canvasElement)].sort()).toEqual(
        [...slots].sort(),
      );
      await expect(
        canvasElement.querySelectorAll(".sys-room-view-peek"),
      ).toHaveLength(1);
    },
  };
}

const IDLE_SLOTS = ["more", "mute"];
const LIVE_SLOTS = ["more", "mute", "comment", "pause"];
const PAUSED_SLOTS = ["more", "mute", "comment", "stop"];
const RAIL_NOTE =
  "The embedded host on a short landscape phone: a header of one row when its parts fit (a second row when they do not), four tiles sized by the height left, the Comments peek under them and a 2x3 rail on the right edge (Mute, Record and Pause or Stop on the thumb side; More and Comment beside them). The tab bar has folded into the header's Stage menu.";

export const HostLandscapeEmbeddedIdle: Story = hostLandscape(
  35.5,
  { phase: WAITING },
  IDLE_SLOTS,
  `${RAIL_NOTE} Idle at 568 px wide: Record, Mute and More.`,
);

export const HostLandscapeEmbeddedLive: Story = hostLandscape(
  35.5,
  { phase: LIVE },
  LIVE_SLOTS,
  `${RAIL_NOTE} Live: Stop take (hold), Pause, Comment, Mute and More.`,
);

export const HostLandscapeEmbeddedLiveWide: Story = hostLandscape(
  43.75,
  { phase: LIVE },
  LIVE_SLOTS,
  "The same room at 700 px wide: the tiles widen, the rail keeps its size.",
);

export const HostLandscapeEmbeddedPaused: Story = hostLandscape(
  35.5,
  { phase: { kind: "paused", clockSec: 1230 } },
  PAUSED_SLOTS,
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
  ["more"],
  `${RAIL_NOTE} Saving after Stop: the rail keeps the status line and More.`,
);

export const HostLandscapeEmbeddedSaved: Story = hostLandscape(
  35.5,
  {
    phase: { kind: "saved" },
    people: [{ ...MAYA_YOU, saving: "saved" }, ...SAVED_GUESTS],
  },
  IDLE_SLOTS,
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
  LIVE_SLOTS,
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
    IDLE_SLOTS,
    "Record's reason, printed above the rail's controls with a long guest name. It wraps inside the rail and the controls stay reachable.",
  ),
  play: async ({ canvasElement }) => {
    const reason = canvasElement.querySelector<HTMLElement>(".sys-dock-reason");
    await expect(reason).not.toBeNull();
    await expect(reason?.textContent).toContain("Alexandria");
    await expect(
      within(canvasElement).getByRole("button", { name: "Record" }),
    ).toBeDisabled();
  },
};

const DECLINED_JON: RoomPerson = { ...JON_YOU, presence: "declined" };

const declinedBar = (root: HTMLElement) =>
  within(root.querySelector<HTMLElement>(".sys-declined-bar") ?? root);

export const GuestDeclinedDuringTake: Story = {
  args: {
    people: [HOST, DECLINED_JON, ANNEKE_GUEST],
    declined: { onJoin: fn() },
  },
  play: async ({ canvasElement }) => {
    const bar = declinedBar(canvasElement);
    await expect(bar.getByText("You're not being recorded.")).toBeVisible();
    await expect(
      bar.getByRole("button", { name: "Join recording" }),
    ).toBeDisabled();
    await expect(bar.getByText("You can join after this take.")).toBeVisible();
    await expect(
      within(canvasElement).getByRole("group", { name: /Jon, declined/i }),
    ).toBeInTheDocument();
  },
};

export const GuestDeclinedCanRejoin: Story = {
  args: {
    people: [HOST, DECLINED_JON, ANNEKE_GUEST],
    phase: WAITING,
    declined: { onJoin: fn() },
  },
  play: async ({ args, canvasElement }) => {
    const join = declinedBar(canvasElement).getByRole("button", {
      name: "Join recording",
    });
    await expect(join).toBeEnabled();
    await userEvent.click(join);
    await expect(args.declined?.onJoin).toHaveBeenCalledTimes(1);
  },
};

export const ProducerNotNow: Story = {
  args: {
    seat: "producer",
    people: [HOST, JON_YOU, ANNEKE_GUEST],
    selfId: "p_rosa",
    declined: { onJoin: fn() },
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getByRole("region", { name: "Not in the room" }),
    ).toBeVisible();
    await expect(
      canvas.getByText("You're not in the room yet. You won't be recorded."),
    ).toBeVisible();
    await expect(
      canvas.getByRole("button", { name: "Join to listen" }),
    ).toBeEnabled();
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
  play: async ({ canvasElement }) => {
    await expect(
      within(canvasElement).getByRole("button", { name: "Join to listen" }),
    ).toBeEnabled();
    await expect(
      canvasElement.querySelector(".sys-room-view-body"),
    ).toHaveAttribute("inert");
  },
};

export const GuestDeclinedPhone: Story = {
  args: {
    viewerWidth: "phone",
    people: [HOST, DECLINED_JON, ANNEKE_GUEST],
    notes: NOTES,
    declined: { onJoin: fn() },
  },
  play: async ({ canvasElement }) => {
    const bar = declinedBar(canvasElement);
    await expect(
      bar.getByRole("button", { name: "Join recording" }),
    ).toBeDisabled();
    await expect(
      canvasElement.querySelector(".sys-room-view-body"),
    ).toHaveAttribute("inert");
  },
};
