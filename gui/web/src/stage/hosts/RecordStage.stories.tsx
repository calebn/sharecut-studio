import type { Meta, StoryObj } from "@storybook/react-vite";
import type { ReactNode } from "react";
import { fn, userEvent, within } from "storybook/test";
import { useRecordHostStore } from "../../record";
import { HostRoomProvider } from "../../record/hostRoomContext";
import { useHostRoom } from "../../record/useHostRoom";
import {
  portaledOverlayParameters,
  studioViewports,
  viewportStoryParameters,
} from "../../storybook/storyLayout";
import { MIRA } from "../../test/episodeFixture";
import { recordParticipant, recordSnapshot } from "../../test/fixtures";
import { episodeBeforeEach, withEpisode } from "../../test/withEpisode";
import { StageFrame } from "../frame/StageFrame";
import { CHECKED_AT, storedItem } from "./inboxStoryData";
import {
  LIVE_VIDEO_SESSION_ID,
  liveVideoFeed,
  person,
  video,
} from "./liveVideoStoryData";
import { StageHost, type StageHostProps } from "./StageHost";
import { loadAllStages } from "./stageCode";

function HostRoom({ children }: { children: ReactNode }) {
  const room = useHostRoom({}, { hydrate: true });
  return <HostRoomProvider value={room}>{children}</HostRoomProvider>;
}

const meta: Meta<StageHostProps> = {
  loaders: [loadAllStages],
  title: "Stages/Record/Host",
  component: StageHost,
  beforeEach: episodeBeforeEach,
  render: ({ guestShare, loadFailure }) => (
    <StageFrame guestShare={guestShare}>
      {(viewAnchor) => (
        <>
          <StageHost
            viewAnchor={viewAnchor}
            guestShare={guestShare}
            loadFailure={loadFailure}
          />
        </>
      )}
    </StageFrame>
  ),
  decorators: [
    withEpisode,
    (Story) => (
      <div data-daw-app-chrome>
        <HostRoom>
          <Story />
        </HostRoom>
      </div>
    ),
  ],
  parameters: {
    ...viewportStoryParameters,
    ...portaledOverlayParameters,
    viewport: { options: studioViewports },
    episode: { state: { stage: "record" } },
    docs: {
      description: {
        component:
          "The Record stage host: the embedded Room view with its Takes tray. The room hook lives in the app shell, so a live take keeps running while another stage is up; the Player is hidden here.\n\n**Motion.** The live clock ticks once a second. Nothing else moves.",
      },
    },
  },
  globals: { viewport: { value: "desktop", isRotated: false } },
};

export default meta;
type Story = StoryObj<StageHostProps>;

const phone = {
  globals: { viewport: { value: "mobile360", isRotated: false } },
} as const;

const FAILURE = {
  source: "shell",
  cause: { audience: "host", kind: "not-answering" },
  name: "Rosa and Maya",
  onRetry: fn(),
} as const;

const STATE = "GET /api/record/state";

const host = recordParticipant({
  participant_id: "p_host",
  role: "host",
  display_name: "Maya Okafor",
});
const guest = recordParticipant({
  participant_id: "p_ava",
  role: "guest",
  display_name: "Ava Lindgren",
});

const room = (over: Partial<ReturnType<typeof recordSnapshot>> = {}) =>
  recordSnapshot({
    participants: [host, guest],
    start_blockers: [],
    ...over,
  });

const withRoom = (snapshot: ReturnType<typeof recordSnapshot> | null) => ({
  episode: {
    state: { stage: "record" as const },
    record: snapshot ?? undefined,
    ...(snapshot
      ? { responses: { [STATE]: snapshot } }
      : { noContent: [STATE] }),
  },
});

export const NoRoom: Story = {
  parameters: withRoom(null),
  play: async ({ canvasElement }) => {
    await within(canvasElement).findByRole("button", {
      name: "Create record room",
    });
  },
};

export const NoRoomWithTarget: Story = {
  parameters: {
    episode: {
      ...withRoom(null).episode,
      state: {
        stage: "record" as const,
        pendingRecordTarget: {
          kind: "replace" as const,
          from_sec: 4,
          to_sec: 7,
          track_ids: [MIRA],
          script: "…the reason we didn't ship it…",
        },
      },
    },
  },
  play: async ({ canvasElement }) => {
    await within(canvasElement).findByRole("region", { name: "Record target" });
  },
};

export const TargetGone: Story = {
  parameters: {
    episode: {
      ...withRoom(null).episode,
      state: {
        stage: "record" as const,
        pendingRecordTarget: {
          kind: "replace" as const,
          from_sec: 4,
          to_sec: 99_999,
          track_ids: [MIRA],
          script: "…the reason we didn't ship it…",
        },
      },
    },
  },
  play: async ({ canvasElement }) => {
    await within(canvasElement).findByRole("button", { name: "Back to Edit" });
  },
};

export const HostEndedSessionSummary: Story = {
  parameters: {
    episode: {
      state: { stage: "record" as const },
      noContent: [STATE],
      responses: {
        "GET /api/record/sessions": {
          sessions: [
            {
              session_id: "s1",
              number: 1,
              planned_number: 1,
              name: null,
              state: "ended",
              target_kind: null,
              takes: [
                { take_index: 0, recording_ms: 420_000 },
                { take_index: 1, recording_ms: 304_000 },
              ],
              participants: [
                {
                  participant_id: "p_ava",
                  display_name: "Ava Lindgren",
                  role: "guest",
                  track_id: MIRA,
                },
                {
                  participant_id: "p_sam",
                  display_name: "Sam",
                  role: "guest",
                  track_id: null,
                },
              ],
              landed: true,
              ended_at: "2026-10-25T18:00:00Z",
            },
          ],
        },
      },
    },
  },
  play: async ({ canvasElement }) => {
    await within(canvasElement).findByRole("region", { name: /^Session 1/ });
  },
};

const storedSessions = (state: "open" | "ended") => ({
  sessions: [
    {
      session_id: "s1",
      number: 1,
      planned_number: 1,
      name: null,
      state,
      target_kind: null,
      takes: [{ take_index: 0, recording_ms: 420_000 }],
      participants: [
        {
          participant_id: "p_ava",
          display_name: "Ava Lindgren",
          role: "guest",
          track_id: null,
          recovery_status: "incomplete",
          missing_takes: [0],
          inbox: [storedItem({ take_index: 0 })],
        },
      ],
      landed: false,
      ended_at: state === "ended" ? "2026-10-25T18:00:00Z" : null,
    },
  ],
  inbox_other: [
    storedItem({
      envelope_id: "e2",
      state: "needs_attention",
      reason: "unmatched",
      kind: null,
      take_index: null,
      session_id: null,
    }),
  ],
  inbox_checked_at: CHECKED_AT,
});

export const StoredWithNoRoom: Story = {
  parameters: {
    episode: {
      state: { stage: "record" as const },
      noContent: [STATE],
      responses: { "GET /api/record/sessions": storedSessions("ended") },
    },
  },
  play: async ({ canvasElement }) => {
    await within(canvasElement).findByRole("region", {
      name: "Recordings in temporary storage",
    });
  },
};

export const StoredUnderOpenRoom: Story = {
  parameters: {
    episode: {
      ...withRoom(room({ state: "recording", recording_ms: 70_000 })).episode,
      responses: {
        [STATE]: room({ state: "recording", recording_ms: 70_000 }),
        "GET /api/record/sessions": storedSessions("open"),
      },
    },
  },
  play: async ({ canvasElement }) => {
    await within(canvasElement).findByRole("region", {
      name: "Recordings in temporary storage",
    });
  },
};

export const LookingForRoom: Story = {
  parameters: {
    episode: { state: { stage: "record" }, hang: [STATE] },
  },
  play: async ({ canvasElement }) => {
    await within(canvasElement).findByText("Looking for a record room…");
  },
};

export const LookupFailed: Story = {
  parameters: { episode: { state: { stage: "record" } } },
  play: async ({ canvasElement }) => {
    await within(canvasElement).findByRole("button", { name: "Check again" });
  },
};

export const Lobby: Story = {
  parameters: withRoom(
    room({ state: "lobby", take_index: -1, recording_ms: 0 }),
  ),
  play: async ({ canvasElement }) => {
    await within(canvasElement).findByRole("button", { name: "Record" });
  },
};

export const LiveCameraVideo: Story = {
  parameters: withRoom(
    room({
      state: "recording",
      session_id: LIVE_VIDEO_SESSION_ID,
      video_enabled: true,
      take_index: 0,
      recording_ms: 600_000,
    }),
  ),
  beforeEach: () => {
    useRecordHostStore.getState().setRecoverySessions(
      "/p",
      liveVideoFeed(
        ["Ava", "Sam", "Kim", "Lee"].map((name) =>
          person(
            name,
            video({
              saved_sec: 480,
              arriving_sec: 1020,
              sending_sec: 300,
              refused: [
                { reason: "host_away", sec: 300, takes: [0], may_arrive: true },
              ],
            }),
          ),
        ),
      ),
      Date.now(),
    );
    return () => useRecordHostStore.getState().setRecoverySessions(null, [], 0);
  },
  play: async ({ canvasElement }) => {
    await within(canvasElement).findByRole("button", { name: /Camera video/ });
  },
};

export const HostPickupFromSelection: Story = {
  parameters: {
    episode: {
      state: {
        stage: "record" as const,
        pendingRecordTarget: {
          kind: "replace" as const,
          from_sec: 4,
          to_sec: 7,
          track_ids: [MIRA],
          script: "…the reason we didn't ship it…",
        },
      },
      record: room({ state: "lobby", take_index: -1, recording_ms: 0 }),
      responses: {
        [STATE]: room({ state: "lobby", take_index: -1, recording_ms: 0 }),
        "POST /api/record/command": room({
          state: "lobby",
          take_index: -1,
          recording_ms: 0,
          target: {
            kind: "replace",
            from_sec: 4,
            to_sec: 7,
            track_ids: [MIRA],
          },
        }),
      },
    },
  },
  play: async ({ canvasElement }) => {
    await within(canvasElement).findByText("Replaces 0:04-0:07");
  },
};

export const Live: Story = {
  parameters: withRoom(room({ state: "recording", recording_ms: 70_000 })),
  play: async ({ canvasElement }) => {
    await within(canvasElement).findByRole("button", { name: "Stop take" });
  },
};

export const Paused: Story = {
  parameters: withRoom(room({ state: "paused", recording_ms: 70_000 })),
  play: async ({ canvasElement }) => {
    await within(canvasElement).findByRole("button", {
      name: "Resume recording",
    });
  },
};

export const SavingTakes: Story = {
  parameters: withRoom(
    room({
      state: "stopped",
      take_index: 0,
      takes: [
        {
          take_index: 0,
          session_start_wall_ms: 1000,
          session_start_iso: "2026-10-01T10:00:00Z",
          stopped_wall_ms: 91_000,
          pauses: [],
          consented_participant_ids: ["p_host", "p_ava"],
        },
      ],
    }),
  ),
  play: async ({ canvasElement }) => {
    const peek = canvasElement.querySelector<HTMLElement>(
      ".sys-room-view-peek",
    );
    if (peek) {
      await userEvent.click(peek);
    }
    const screen = within(canvasElement.ownerDocument.body);
    await userEvent.click(await screen.findByRole("tab", { name: "Takes" }));
  },
};

export const MoreSheet: Story = {
  parameters: withRoom(
    room({ state: "lobby", take_index: -1, recording_ms: 0 }),
  ),
  play: async ({ canvasElement }) => {
    await userEvent.click(
      await within(canvasElement).findByRole("button", { name: "More" }),
    );
    await within(document.body).findByRole("dialog", { name: "More" });
  },
};

export const MoreSheetGuestsSeeNotes: Story = {
  parameters: withRoom(
    room({
      state: "lobby",
      take_index: -1,
      recording_ms: 0,
      guests_see_notes: true,
    }),
  ),
  play: async ({ canvasElement }) => {
    await openMoreSheet(canvasElement);
  },
};

const openMoreSheet = async (canvasElement: HTMLElement) => {
  await userEvent.click(
    await within(canvasElement).findByRole("button", { name: "More" }),
  );
  return within(document.body).findByRole("dialog", { name: "More" });
};

export const MoreSheetRoomTone: Story = {
  ...phone,
  parameters: withRoom(
    room({ state: "lobby", take_index: -1, recording_ms: 0 }),
  ),
  play: async ({ canvasElement }) => {
    await openMoreSheet(canvasElement);
  },
};

export const MoreSheetRoomToneDuringTake: Story = {
  ...phone,
  parameters: withRoom(
    room({ state: "recording", take_index: 0, recording_ms: 5_000 }),
  ),
  play: async ({ canvasElement }) => {
    await openMoreSheet(canvasElement);
  },
};

export const MoreSheetRoomToneNobodyJoined: Story = {
  parameters: withRoom(
    room({
      state: "lobby",
      take_index: -1,
      recording_ms: 0,
      participants: [host],
      start_blockers: [{ code: "no_recorder" }],
    }),
  ),
  play: async ({ canvasElement }) => {
    await openMoreSheet(canvasElement);
  },
};

export const Loading: Story = {
  parameters: { episode: { state: { stage: "record", project: null } } },
  play: async ({ canvasElement }) => {
    await within(canvasElement).findByRole("main", { name: "Record" });
  },
};

export const LoadError: Story = {
  args: { loadFailure: FAILURE },
  parameters: { episode: { state: { stage: "record", project: null } } },
  play: async ({ canvasElement }) => {
    const host = canvasElement.querySelector<HTMLElement>(
      "[data-stage-host='record']",
    );
    await userEvent.click(
      await within(host as HTMLElement).findByRole("button", {
        name: "Try again",
      }),
    );
  },
};

export const PhoneLive: Story = {
  ...phone,
  parameters: withRoom(room({ state: "recording", recording_ms: 70_000 })),
  play: async ({ canvasElement }) => {
    await within(canvasElement).findByRole("button", { name: "Stop take" });
  },
};

export const GuestViewer: Story = {
  args: { guestShare: true },
  parameters: { episode: { role: "viewer", state: { stage: "record" } } },
  play: async ({ canvasElement }) => {
    await within(canvasElement).findByText("This link can't open that");
  },
};
