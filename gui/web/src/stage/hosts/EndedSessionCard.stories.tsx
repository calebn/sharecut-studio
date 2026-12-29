import type { Meta, StoryObj } from "@storybook/react-vite";
import { expect, fn, userEvent, within } from "storybook/test";
import type { RecordSessionSummary } from "../../record";
import {
  portaledOverlayParameters,
  studioViewports,
  viewportStoryParameters,
} from "../../storybook/storyLayout";
import { EndedSessionCard } from "./EndedSessionCard";
import { CHECKED_AT, LONG_NAME, storedItem } from "./inboxStoryData";

const session: RecordSessionSummary = {
  session_id: "s1",
  number: 2,
  planned_number: 2,
  name: null,
  state: "ended",
  target_kind: null,
  takes: [
    { take_index: 0, recording_ms: 360_000 },
    { take_index: 1, recording_ms: 300_000 },
  ],
  participants: [
    {
      participant_id: "p_ava",
      display_name: "Ava Lindgren",
      role: "guest",
      track_id: "t_ava",
      recovery_status: "received",
      missing_takes: [],
      landed_takes: [0, 1],
      land_failed_takes: [],
      conflict_reason: null,
      recovery_link: null,
    },
    {
      participant_id: "p_sam",
      display_name: "Sam",
      role: "guest",
      track_id: null,
      recovery_status: "received",
      missing_takes: [],
      landed_takes: [0, 1],
      land_failed_takes: [],
      conflict_reason: null,
      recovery_link: null,
    },
  ],
  landed: true,
  ended_at: "2026-10-25T18:00:00Z",
};
const tracks = [
  { id: "t_host", label: "Host" },
  { id: "t_ava", label: "Ava" },
];

const meta: Meta<typeof EndedSessionCard> = {
  title: "Stages/Record/Ended session card",
  component: EndedSessionCard,
  tags: ["autodocs"],
  parameters: {
    ...viewportStoryParameters,
    ...portaledOverlayParameters,
    viewport: { options: studioViewports },
    docs: {
      description: {
        component:
          "The previous session on the Record stage, drawn as the Session group: the title (the saved name, else Session N · date), a stats line like 2 people · 3 takes · 12:04, one row per person, and the hand-off in the footer. It shows no transcription ring or target chip, since a recorded session has neither. Once a session has landed, each person's track is a menu of the project's tracks, ending in New track; picking a track moves all of that person's clips of the session there, keeping their start times, as one undo step. New track first adds a track named for the person. A landed session with clips on the timeline has the primary Edit Session N in the footer, which opens Edit at the session start with its clips selected. A person whose clips sit on several tracks reads Several tracks. A landed, numbered session has a Rename button beside the title: it opens a text field (Enter or leaving saves, Escape cancels, 80 characters at most), the name replaces the Session N · date heading, and an emptied field clears it. A person with camera video has a line on how much is saved, still to arrive, dropped or unusable; someone the host removed has a row of their own with only that, when they stopped being recorded, their recordings in temporary storage and, while more of their recordings could arrive, Stop adding recordings (asked in place), which then reads that no more will be accepted. Without a landing, with one track or with no clips found, the row is plain text.\n\n**Motion.** None beyond the shared Menu drop-in.",
      },
    },
  },
  args: {
    now: Date.now(),
    session,
    trackNames: new Map(tracks.map((t) => [t.id, t.label])),
    tracks,
    movable: new Set(["p_ava", "p_sam"]),
    onRemap: fn(),
    onNewTrack: fn(),
    onEdit: fn(),
    onRename: fn(),
    hasClips: true,
  },
};

export default meta;
type Story = StoryObj<typeof EndedSessionCard>;

export const Default: Story = {};

export const MenuOpen: Story = {
  play: async ({ canvasElement, args }) => {
    const canvas = within(canvasElement);
    await userEvent.click(
      canvas.getByRole("button", { name: "Track for Ava Lindgren: Ava" }),
    );
    const menu = within(
      await within(canvasElement.ownerDocument.body).findByRole("menu"),
    );
    await expect(
      menu.getByRole("menuitemradio", { name: "Ava" }),
    ).toHaveAttribute("aria-checked", "true");
    await userEvent.click(menu.getByRole("menuitemradio", { name: "Host" }));
    await expect(args.onRemap).toHaveBeenCalledWith("p_ava", "t_host");
  },
};

export const Renamed: Story = {
  args: { session: { ...session, name: "Cold open" } },
};

export const Renaming: Story = {
  args: { session: { ...session, name: "Cold open" } },
  play: async ({ canvasElement, args }) => {
    const canvas = within(canvasElement);
    await userEvent.click(
      canvas.getByRole("button", { name: "Rename session" }),
    );
    const field = canvas.getByRole("textbox", { name: "Session name" });
    await expect(field).toHaveFocus();
    await userEvent.clear(field);
    await userEvent.type(field, "Interview{Enter}");
    await expect(args.onRename).toHaveBeenCalledWith("Interview");
  },
};

export const Phone: Story = {
  globals: { viewport: { value: "mobile360", isRotated: false } },
};

export const Busy: Story = { args: { busy: true } };

export const NotLanded: Story = {
  args: { session: { ...session, landed: false } },
};

export const EditHandoff: Story = {
  play: async ({ canvasElement, args }) => {
    const canvas = within(canvasElement);
    await userEvent.click(
      canvas.getByRole("button", { name: "Edit Session 2" }),
    );
    await expect(args.onEdit).toHaveBeenCalledTimes(1);
  },
};

const pickupPlay: Story["play"] = async ({ canvasElement, args }) => {
  const canvas = within(canvasElement);
  await userEvent.click(canvas.getByRole("button", { name: "Review pickup" }));
  await expect(args.onReviewPickup).toHaveBeenCalledTimes(1);
};

export const ReviewPickupInsert: Story = {
  args: {
    session: { ...session, landed: false, number: null, target_kind: "insert" },
    hasClips: false,
    onReviewPickup: fn(),
  },
  play: pickupPlay,
};

export const ReviewPickupReplace: Story = {
  args: {
    session: {
      ...session,
      landed: false,
      number: null,
      target_kind: "replace",
    },
    hasClips: false,
    onReviewPickup: fn(),
  },
  play: pickupPlay,
};

export const NoClipsOnTimeline: Story = {
  args: { hasClips: false, movable: new Set<string>() },
};

const firstParticipant = session.participants[0];
if (!firstParticipant) throw new Error("Expected session participant fixture");

export const CameraVideo: Story = {
  args: {
    session: {
      ...session,
      participants: [
        {
          ...firstParticipant,
          video: {
            saved_sec: 1440,
            arriving_sec: 300,
            sending_sec: 0,
            refused: [],
            not_agreed_sec: 0,
            unfinished_sec: 0,
            failed_sec: 0,
            unused: [],
            held: [{ reason: "disk_full", sec: 120 }],
          },
        },
      ],
      removed_people: [
        {
          participant_id: "p_noor",
          display_name: "Noor",
          recorded_until: [{ take_index: 1, recording_ms: 124_000 }],
          video: {
            saved_sec: 600,
            arriving_sec: 0,
            sending_sec: 0,
            refused: [],
            not_agreed_sec: 300,
            unfinished_sec: 0,
            failed_sec: 0,
            unused: [],
            held: [],
          },
        },
      ],
    },
  },
};

const unused = (kind: "not_added" | "discarded", take_index: number) => ({
  kind,
  take_index,
  segment_index: 0,
  sec: 724,
  size_bytes: 900_000_000,
  file: `media/video_segments/s/p/take-${take_index}-seg-0-0.mp4`,
});

export const UnusedCameraVideo: Story = {
  args: {
    onAddVideo: fn(),
    onDeleteVideo: fn(),
    onShowVideo: fn(),
    session: {
      ...session,
      participants: [
        {
          ...firstParticipant,
          video: {
            saved_sec: 0,
            arriving_sec: 0,
            sending_sec: 0,
            refused: [],
            not_agreed_sec: 0,
            unfinished_sec: 0,
            failed_sec: 0,
            held: [],
            unused: [unused("not_added", 0), unused("discarded", 1)],
          },
        },
      ],
    },
  },
};

export const NewTrackWithOneTrack: Story = {
  args: {
    tracks: [{ id: "t_ava", label: "Ava" }],
    session: {
      ...session,
      participants: [firstParticipant],
    },
  },
  play: async ({ canvasElement, args }) => {
    const canvas = within(canvasElement);
    await userEvent.click(
      canvas.getByRole("button", { name: "Track for Ava Lindgren: Ava" }),
    );
    const menu = within(
      await within(canvasElement.ownerDocument.body).findByRole("menu"),
    );
    await userEvent.click(menu.getByRole("menuitem", { name: "New track" }));
    await expect(args.onNewTrack).toHaveBeenCalledWith("p_ava");
  },
};

const stored = (
  ...over: Partial<(typeof session.participants)[number]>[]
): RecordSessionSummary => ({
  ...session,
  landed: false,
  participants: over.map((person) => ({ ...firstParticipant, ...person })),
});

const storageArgs = {
  hasClips: false,
  inboxCheckedAt: CHECKED_AT,
  onCopyRecoveryLink: fn(),
};

const waiting = {
  recovery_status: "incomplete" as const,
  landed_takes: [0],
  missing_takes: [1],
  inbox: [storedItem()],
};

const attention = {
  participant_id: "p_sam",
  display_name: "Sam",
  recovery_status: "incomplete" as const,
  landed_takes: [],
  missing_takes: [0, 1],
  inbox: [
    storedItem({
      envelope_id: "e2",
      state: "needs_attention",
      reason: "other",
      take_index: 0,
    }),
    storedItem({
      envelope_id: "e3",
      state: "needs_attention",
      reason: "disk_full",
    }),
  ],
};

export const StorageWaiting: Story = {
  args: { ...storageArgs, session: stored(waiting) },
};

export const StorageAttention: Story = {
  args: { ...storageArgs, session: stored(attention) },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getByRole("button", { name: "Copy recovery link for Sam" }),
    ).toHaveAccessibleDescription(/Copy the recovery link and ask Sam/);
  },
};

export const StorageMixed: Story = {
  args: { ...storageArgs, session: stored(waiting, attention) },
};

export const StorageHeldWithoutCheck: Story = {
  args: {
    ...storageArgs,
    inboxCheckedAt: null,
    session: stored({
      recovery_status: "incomplete",
      landed_takes: [0],
      missing_takes: [1],
      held_takes: [1],
    }),
  },
  play: async ({ canvasElement }) => {
    await expect(
      within(canvasElement).getByText(
        "1 take arrived but ShareCut hasn't finished adding it to the timeline.",
      ),
    ).toBeVisible();
  },
};

export const StorageLongNamePhone: Story = {
  args: {
    ...storageArgs,
    session: stored({ ...attention, display_name: LONG_NAME }),
  },
  globals: { viewport: { value: "mobile360", isRotated: false } },
};

const received = {
  recovery_status: "received" as const,
  landed_takes: [0, 1],
  missing_takes: [],
};

const says = (...texts: string[]): Story["play"] =>
  async function play({ canvasElement }) {
    for (const text of texts) {
      await expect(within(canvasElement).getByText(text)).toBeVisible();
    }
  };

export const StorageRemovedPersonHeld: Story = {
  args: {
    ...storageArgs,
    session: {
      ...stored({ ...received, inbox: [] }),
      removed_people: [
        {
          participant_id: "p_noor",
          display_name: LONG_NAME,
          recorded_until: [{ take_index: 1, recording_ms: 124_000 }],
          video: null,
          inbox: [
            storedItem({
              state: "needs_attention",
              reason: "past_removal",
              take_index: 1,
            }),
          ],
        },
      ],
    },
  },
  play: async ({ canvasElement }) => {
    await expect(
      within(canvasElement).getByText(/had recorded when you removed them\./),
    ).toBeVisible();
  },
};

const refusable = (audio: "can_refuse" | "refused"): Story["args"] => ({
  ...storageArgs,
  onStopAddingAudio: fn(),
  session: {
    ...stored({ ...received, inbox: [] }),
    removed_people: [
      {
        participant_id: "p_noor",
        display_name: "Noor",
        recorded_until: [{ take_index: 1, recording_ms: 124_000 }],
        video: null,
        audio,
      },
    ],
  },
});

export const RemovedPersonCanRefuse: Story = {
  args: refusable("can_refuse"),
  globals: { viewport: { value: "mobile360", isRotated: false } },
};

export const RemovedPersonConfirm: Story = {
  ...RemovedPersonCanRefuse,
  play: async ({ canvasElement }) => {
    await userEvent.click(
      within(canvasElement).getByRole("button", {
        name: "Stop adding recordings from Noor",
      }),
    );
    await expect(
      within(canvasElement).getByRole("button", { name: "Keep adding" }),
    ).toHaveFocus();
  },
};

export const RemovedPersonRefused: Story = {
  args: refusable("refused"),
  play: says(
    "ShareCut won't accept any more audio from Noor in this recording session.",
  ),
};

export const StorageNotConfirmed: Story = {
  args: {
    ...storageArgs,
    session: stored({
      ...received,
      inbox: [
        storedItem({
          state: "needs_attention",
          reason: "no_key",
          take_index: 0,
        }),
      ],
    }),
  },
  play: says("Not confirmed"),
};

export const StorageTakesReceived: Story = {
  args: {
    ...storageArgs,
    session: stored({
      ...received,
      inbox: [
        storedItem({
          reason: "room_tone_exists",
          kind: "room_tone",
          take_index: null,
        }),
      ],
    }),
  },
  play: says("Takes received"),
};

export const StoragePartlyAbsent: Story = {
  args: {
    ...storageArgs,
    inboxCheckedAt: null,
    session: stored({
      recovery_status: "incomplete",
      landed_takes: [],
      missing_takes: [0, 1],
      held_takes: [0],
      partly_absent_takes: [0],
      absent_takes: [1],
    }),
  },
  play: says(
    "Part of take 1 arrived but ShareCut hasn't finished adding it to the timeline. 1 take not received yet. Part of take 1 not received yet.",
  ),
};

export const StorageDifferentAudio: Story = {
  args: {
    ...storageArgs,
    session: stored({
      ...received,
      inbox: [
        storedItem({
          state: "needs_attention",
          reason: "landed_different",
          take_index: 0,
        }),
      ],
    }),
  },
  play: async ({ canvasElement }) => {
    const card = within(canvasElement);
    await expect(card.queryByText("Received")).toBeNull();
    await expect(
      card.queryByRole("button", { name: /Review|Try placing/ }),
    ).toBeNull();
  },
};
