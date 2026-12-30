import { lastClipEndSec } from "../../edit/pickupTarget";
import {
  filterRosterAnnouncement,
  type GoneGuestNotice,
  HEARING_COPY,
  HOST_PARTICIPANT_ID,
  LOCAL_KEEPER_COPY,
  MIC_RETRY_LABEL,
  moreRoomToneReason,
  preRollLeftMs,
  RECORD_ROOM_RECONNECTING_COPY,
  type RecordSnapshot,
  roomToneRoundLeftMs,
  type SegmentAckRow,
  type SessionTarget,
  type StartBlockerItem,
  type TakeInput as TrayInput,
  type useTakeAnnouncement,
  type VideoArrival,
} from "../../record";
import { clockText } from "../../system/roomPhase";
import type { SessionTargetView } from "../../system/sessionTargetText";
import type { TakeInput, TakeLineInput } from "../../system/takesTrayModel";
import { BUSY_REASON } from "../../ui/disabledReason";
import type { RecordNotice, SrNote } from "./RecordStageView";
import { videoArrivalNotes } from "./videoArrivalNotes";

export function startDisabledReason(
  blocked: boolean,
  blockers: readonly StartBlockerItem[],
): string | undefined {
  if (!blocked || blockers.length === 0) {
    return undefined;
  }
  return blockers.map((item) => item.text).join(" ");
}

function progressOf(rows: readonly SegmentAckRow[]): {
  done: number;
  total: number;
} {
  let done = 0;
  let total = 0;
  for (const row of rows) {
    const parts = row.expected_parts ?? 0;
    total += parts;
    done += row.file_ack ? parts : row.acked_parts.length;
  }
  return total > 0 ? { done, total } : { done: 0, total: 1 };
}

function lineOf(
  person: TrayInput["people"][number],
  open: boolean,
  rows: readonly SegmentAckRow[],
): TakeLineInput {
  switch (person.status) {
    case "saved":
      return { kind: "saved" };
    case "failed":
      return { kind: "land-failed" };
    case "saving":
      return { kind: "saving", ...progressOf(rows) };
    case "saving-indeterminate":
      return { kind: "saving-indeterminate" };
    case "waiting":
      return open ? { kind: "saving", done: 0, total: 1 } : { kind: "offline" };
    case "not-recorded":
      return { kind: "not-recorded", theirs: true };
    case "partly-saved":
      return {
        kind: "partly-saved",
        keptSec: person.coverage?.keptSec ?? 0,
        takeSec: person.coverage?.takeSec ?? 0,
        theirs: true,
      };
  }
}

export function trayTakes(
  inputs: readonly TrayInput[],
  snapshot: RecordSnapshot | null,
  segments: readonly SegmentAckRow[],
): TakeInput[] {
  if (!snapshot) {
    return [];
  }
  const colors = new Map(
    snapshot.participants.map((person, index) => [
      person.participant_id,
      index,
    ]),
  );
  return inputs.map((take) => ({
    id: `take-${take.takeIndex}`,
    number: take.take,
    lengthSec: take.lengthSec,
    live: take.open,
    people: take.people.map((person) => {
      const rows = segments.filter(
        (row) =>
          row.take_index === take.takeIndex && row.participant_id === person.id,
      );
      return {
        person: {
          name: person.name,
          colorIndex: colors.get(person.id) ?? 0,
        },
        line: lineOf(person, take.open, rows),
        clipTimes: person.clipping?.regions.map((region) =>
          clockText(region.startMs / 1000),
        ),
        clipTruncated: person.clipping?.truncated,
      };
    }),
  }));
}

type ClipRegion = NonNullable<
  TrayInput["people"][number]["clipping"]
>["regions"][number];

export function firstClipped(
  inputs: readonly TrayInput[],
  takeIndex: number,
): { participantId: string; region: ClipRegion } | null {
  let first: { participantId: string; region: ClipRegion } | null = null;
  const take = inputs.find((input) => input.takeIndex === takeIndex);
  for (const person of take?.people ?? []) {
    const region = person.clipping?.regions[0];
    if (region && (!first || region.startMs < first.region.startMs)) {
      first = { participantId: person.id, region };
    }
  }
  return first;
}

export function takeIndexOf(id: string): number {
  return Number(id.replace("take-", ""));
}

/** The server's target as the chip shows it; no snapshot target is the server's default, the end. */
export function targetViewOf(
  target: SessionTarget | undefined,
  afterSec: number | undefined,
  empty = false,
): SessionTargetView {
  switch (target?.kind) {
    case "start":
      return { kind: "start" };
    case "insert":
      return { kind: "insert", atSec: target.at_sec };
    case "replace":
      return {
        kind: "replace",
        fromSec: target.from_sec,
        toSec: target.to_sec,
      };
    default:
      return { kind: "end", afterSec, empty };
  }
}

/** The chip's pick as the SetTarget payload; a replace carries the tracks Edit selected. */
export function wireTargetOf(
  view: SessionTargetView,
  trackIds: readonly string[],
): SessionTarget {
  switch (view.kind) {
    case "start":
      return { kind: "start" };
    case "insert":
      return { kind: "insert", at_sec: view.atSec };
    case "replace":
      return {
        kind: "replace",
        from_sec: view.fromSec,
        to_sec: view.toSec,
        track_ids: [...trackIds],
      };
    case "end":
      return { kind: "end" };
  }
}

/** Whether a take landed: the server refuses SetTarget once the session has any take. */
export function targetLocked(snapshot: RecordSnapshot): boolean {
  return (snapshot.takes?.length ?? 0) > 0;
}

export { lastClipEndSec };

/** The host's own kept time on the latest finished take, when their mic left a hole in it. */
export function hostKept(
  inputs: readonly TrayInput[],
): { keptSec: number; takeSec: number } | null {
  const latest = inputs.toSorted((a, b) => a.takeIndex - b.takeIndex).at(-1);
  if (!latest || latest.open) {
    return null;
  }
  const own = latest.people.find((person) => person.id === HOST_PARTICIPANT_ID);
  return own?.status === "partly-saved" ? (own.coverage ?? null) : null;
}

/** Why the More sheet's Room tone cannot run now, the busy transport included. */
export function moreSheetRoomToneReason(
  snapshot: RecordSnapshot,
  elapsedSinceSnapshotMs: number,
  hostCapturing: boolean,
  transportBusy: boolean,
): string | undefined {
  return (
    moreRoomToneReason({
      state: snapshot.state,
      noRecorder: (snapshot.start_blockers ?? []).some(
        (blocker) => blocker.code === "no_recorder",
      ),
      noAcceptedGuest: !snapshot.participants.some(
        (p) => p.role === "guest" && p.consented === true && !p.removed,
      ),
      roundLeftMs: roomToneRoundLeftMs(snapshot, elapsedSinceSnapshotMs),
      hostCapturing,
      preRollLeftMs: Math.max(
        0,
        preRollLeftMs(snapshot, elapsedSinceSnapshotMs) ?? 0,
      ),
    }) ?? (transportBusy ? BUSY_REASON : undefined)
  );
}

export type RecordStageNotesInput = {
  readonly snapshot: RecordSnapshot | null;
  readonly takeAnnouncement: ReturnType<typeof useTakeAnnouncement>;
  readonly hearing: boolean;
  readonly lookingInAnnouncement: {
    readonly seq: number;
    readonly text: string;
  };
  readonly rosterAnnouncement: { readonly seq: number; readonly text: string };
  readonly offline: boolean;
  readonly reconnectCopy: string | null | undefined;
  readonly micCopy: string | null | undefined;
  readonly micFailed: boolean;
  readonly micLost: boolean;
  readonly micError: string | null | undefined;
  readonly micStatus: string | null;
  readonly doneNotice: string | null | undefined;
  readonly onRetryMic?: () => void;
  readonly goneGuests: {
    readonly notices: readonly GoneGuestNotice[];
    readonly ownedLeftTexts: ReadonlySet<string>;
    readonly dismiss: (key: string) => void;
    readonly setHovered: (key: string, hovered: boolean) => void;
    readonly setFocused: (key: string, focused: boolean) => void;
  };
  readonly arrivals: readonly VideoArrival[];
};

/** Derives visible inline notices and screen-reader-only status lines for RecordStage. */
export function buildRecordStageNotes({
  snapshot,
  takeAnnouncement,
  hearing,
  lookingInAnnouncement,
  rosterAnnouncement,
  offline,
  reconnectCopy,
  micCopy,
  micFailed,
  micLost,
  micError,
  micStatus,
  doneNotice,
  onRetryMic,
  goneGuests,
  arrivals,
}: RecordStageNotesInput): { notices: RecordNotice[]; srNotes: SrNote[] } {
  const rosterText = filterRosterAnnouncement(
    rosterAnnouncement.text,
    goneGuests.ownedLeftTexts,
  );
  // Failures live in the Alert slot (roomAlerts); the two always-on lines are for screen readers only, as on the guest page.
  const srNotes: SrNote[] = [];
  const { line, deviceLine } = takeAnnouncement;
  if (deviceLine) {
    srNotes.push({ key: LOCAL_KEEPER_COPY, text: LOCAL_KEEPER_COPY });
  }
  if (line) {
    srNotes.push({ key: `take-${line.seq}`, text: line.text });
  }
  if (hearing) {
    srNotes.push({ key: HEARING_COPY, text: HEARING_COPY });
  }
  if (lookingInAnnouncement.text) {
    srNotes.push({
      key: `looking-in-${lookingInAnnouncement.seq}`,
      text: lookingInAnnouncement.text,
    });
  }
  if (rosterText) {
    srNotes.push({ key: `roster-${rosterAnnouncement.seq}`, text: rosterText });
  }

  const notices: RecordNotice[] = [];
  const note = (text: string) => notices.push({ text });
  if (offline) {
    note(RECORD_ROOM_RECONNECTING_COPY);
  }
  if (reconnectCopy) {
    note(reconnectCopy);
  }
  if (micCopy) {
    notices.push({
      text: micCopy,
      action:
        micFailed && onRetryMic && !micLost
          ? { label: MIC_RETRY_LABEL, onClick: onRetryMic }
          : undefined,
    });
  }
  if (micError && micStatus === "error") {
    note(micError);
  }
  if (doneNotice) {
    note(doneNotice);
  }
  for (const gone of goneGuests.notices) {
    notices.push({
      key: `gone-${gone.key}`,
      text: gone.text,
      action: {
        label: "Dismiss",
        ariaLabel: `Dismiss ${gone.text}`,
        variant: "link",
        onClick: () => goneGuests.dismiss(gone.key),
      },
      onHoverChange: (hovered) => goneGuests.setHovered(gone.key, hovered),
      onFocusChange: (focused) => goneGuests.setFocused(gone.key, focused),
    });
  }

  const video = videoArrivalNotes(arrivals, snapshot);
  notices.push(...video.rows);
  srNotes.push(...video.spoken);

  return { notices, srNotes };
}
