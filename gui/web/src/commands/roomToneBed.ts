import {
  clearExtractedRoomToneBedCommand,
  extractRoomToneBedCommand,
  keepRoomToneBedCommand,
  replaceRoomToneBedCommand,
} from "../api";
import { canManageProjects } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { errorMessage } from "../utils/apiError";
import { toastCopy } from "../utils/toastCatalog";
import { registerCommand } from "./execute";
import { createSingleFlight } from "./singleFlight";
import type { ExecuteResult } from "./types";

const REASONS: Record<string, string> = {
  has_bed: "already has a room tone that was recorded or assigned",
  recorded_bed: "has a room tone that was recorded or assigned, so it stays",
  already_extracted: "already has a room tone cut from this audio",
  no_bed: "has no cut room tone to remove",
  missing_media: "has no audio yet",
  not_dialogue_track: "is not a voice track, so it has no room tone to cut",
  voice_detector_missing:
    "cannot be checked for speech until the voice detector is installed",
  digital_silence: "is digital silence, so there is no room tone to cut",
  no_quiet_run: "has no stretch quiet enough to use",
  too_short: "has no quiet stretch long enough to use",
  rejected: "has a quiet stretch, but it sounds like more than room tone",
  missing_track: "is no longer in this project",
  missing_file: "has an audio file that could not be found",
  source_changed:
    "had its audio change while room tone was being cut, so try again",
  bed_changed:
    "has a room tone file that changed on disk, so it was left alone",
  unreadable_file: "has audio that could not be read, so try again",
  unsafe_path:
    "has no room tone yet because the project folder links outside the project",
  access_denied:
    "has no room tone yet because the project folder is not writable",
  disk_full: "has no room tone yet because the disk is full",
  gated_live: "is still being recorded, so try again when it has finished",
};

const REPLACE_REASONS: Record<string, string> = {
  no_bed: "has no recorded room tone from that session to use",
  bed_missing:
    "cannot use that session's room tone because its file could not be found",
  bed_changed:
    "cannot use that session's room tone because its file changed on disk",
  already_current: "already uses that session's room tone",
  no_track: "has no track chosen for that session's room tone",
  missing_track: "is no longer in this project",
  not_dialogue_track:
    "is not a voice track, so it cannot take that session's room tone",
};

const KEEP_REASONS: Record<string, string> = {
  no_bed: "has no recorded room tone from that session to decide about",
  not_waiting: "has no new room tone from that session waiting for a choice",
};

type RoomToneWish = "extract" | "clear" | "replace" | "keep";

export function roomToneBedReason(
  label: string,
  reason: string,
  wanted: RoomToneWish = "extract",
): string {
  const why =
    (wanted === "replace"
      ? REPLACE_REASONS[reason]
      : wanted === "keep"
        ? KEEP_REASONS[reason]
        : undefined) ??
    REASONS[reason] ??
    "could not be changed";
  return `${label} ${why}`;
}

export function roomToneBedBlocker(
  track: { media_path?: string | null } | undefined,
  host: boolean,
  wanted: RoomToneWish = "extract",
): string | null {
  if (!host) return "Only the host can change room tone";
  if (!track) return "Select a track";
  if (wanted === "extract" && !track.media_path) return "Import audio first";
  return null;
}

const flight = createSingleFlight();

function target(args: Record<string, unknown>) {
  const s = useDawStore.getState();
  const trackId =
    typeof args.trackId === "string" && args.trackId
      ? args.trackId
      : s.selection?.kind === "track"
        ? s.selection.trackId
        : null;
  const track = s.project?.tracks.find((t) => t.id === trackId);
  return { s, track };
}

function sessionBed(args: Record<string, unknown>) {
  const { sessionId, participantId } = args;
  return typeof sessionId === "string" &&
    sessionId &&
    typeof participantId === "string" &&
    participantId
    ? { sessionId, participantId }
    : null;
}

async function change(
  args: Record<string, unknown>,
  verb: {
    busyKey:
      | "roomTone.cutting"
      | "roomTone.removing"
      | "roomTone.replacing"
      | "roomTone.keeping";
    doneKey:
      | "roomTone.cut"
      | "roomTone.removed"
      | "roomTone.replaced"
      | "roomTone.kept";
    failAction: string;
    wanted: RoomToneWish;
  },
): Promise<ExecuteResult> {
  const { s, track } = target(args);
  const session = sessionBed(args);
  const blocker =
    roomToneBedBlocker(track, canManageProjects(s.projectPath), verb.wanted) ??
    ((verb.wanted === "replace" || verb.wanted === "keep") && !session
      ? "Choose a session's room tone"
      : null);
  if (blocker || !track) return { status: "disabled", reason: blocker! };
  const label = track.label || track.id;
  const projectPath = s.projectPath;
  const run = await flight.run(async (): Promise<ExecuteResult> => {
    s.announceStatus(toastCopy(verb.busyKey, label));
    try {
      const outcome =
        verb.wanted === "replace" && session
          ? await replaceRoomToneBedCommand(projectPath, {
              ...session,
              trackId: track.id,
            })
          : verb.wanted === "keep" && session
            ? await keepRoomToneBedCommand(projectPath, session)
            : verb.wanted === "extract"
              ? await extractRoomToneBedCommand(projectPath, track.id)
              : await clearExtractedRoomToneBedCommand(projectPath, track.id);
      const live = useDawStore.getState();
      if (outcome.done) {
        if (verb.wanted === "keep" || verb.wanted === "replace") {
          live.bumpRecordSessions();
        }
        live.announceStatus(
          toastCopy(verb.doneKey, label),
          verb.wanted === "keep" ? undefined : { undo: outcome.historyHead },
        );
        return { status: "ok" };
      }
      const reason = roomToneBedReason(label, outcome.reason, verb.wanted);
      live.announceStatus(reason, { tone: "error" });
      return { status: "disabled", reason, told: true };
    } catch (e) {
      const msg = errorMessage(e);
      useDawStore
        .getState()
        .announceStatus(toastCopy("action.failed", verb.failAction, msg), {
          tone: "error",
        });
      return { status: "disabled", reason: msg, told: true };
    }
  }, "room-tone");
  return run.ran
    ? run.value
    : { status: "disabled", reason: "Room tone is already changing" };
}

export function registerRoomToneBedCommands(): void {
  registerCommand("track.extractRoomTone", (args) =>
    change(args, {
      wanted: "extract",
      busyKey: "roomTone.cutting",
      doneKey: "roomTone.cut",
      failAction: "Room tone",
    }),
  );
  registerCommand("track.clearRoomTone", (args) =>
    change(args, {
      wanted: "clear",
      busyKey: "roomTone.removing",
      doneKey: "roomTone.removed",
      failAction: "Remove room tone",
    }),
  );
  registerCommand("track.replaceRoomTone", (args) =>
    change(args, {
      wanted: "replace",
      busyKey: "roomTone.replacing",
      doneKey: "roomTone.replaced",
      failAction: "Use room tone from a session",
    }),
  );
  registerCommand("track.keepRoomTone", (args) =>
    change(args, {
      wanted: "keep",
      busyKey: "roomTone.keeping",
      doneKey: "roomTone.kept",
      failAction: "Keep the current room tone",
    }),
  );
}
