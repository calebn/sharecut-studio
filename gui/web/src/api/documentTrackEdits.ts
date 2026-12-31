import { DocumentCommand } from "../types/documentCommands.generated";
import {
  type RoomToneBedOutcome,
  roomToneBedOutcome,
} from "./documentEditOutcomes";
import { submitDocumentCommand } from "./documentEdits";

/** Reload project view after a document-plane mutation. */
export async function addTrackCommand(
  projectPath: string,
  opts?: {
    track_id?: string;
    label?: string;
    role?: string;
    speaker?: string;
  },
): Promise<Record<string, unknown>> {
  return submitDocumentCommand(projectPath, DocumentCommand.AddTrack, {
    ...(opts ?? {}),
  });
}

export async function setTrackMediaCommand(
  projectPath: string,
  trackId: string,
  relPath: string,
): Promise<Record<string, unknown>> {
  return submitDocumentCommand(projectPath, DocumentCommand.SetTrackMedia, {
    track_id: trackId,
    rel_path: relPath,
  });
}

export async function renameProjectCommand(
  projectPath: string,
  name: string,
): Promise<Record<string, unknown>> {
  return submitDocumentCommand(projectPath, DocumentCommand.RenameProject, {
    name,
  });
}

/** Name a landed record session; an empty name clears it back to the default heading. */
export async function setRecordSessionNameCommand(
  projectPath: string,
  sessionId: string,
  name: string,
): Promise<Record<string, unknown>> {
  return submitDocumentCommand(
    projectPath,
    DocumentCommand.SetRecordSessionName,
    { session_id: sessionId, name },
  );
}

/** Place a pending staged record session; the reply may carry `needs_confirmation` for a held replace. */
export async function acceptSessionSuggestionCommand(
  projectPath: string,
  suggestionId: string,
  options: { takeIndex?: number; overrideAudioChecks?: boolean } = {},
): Promise<Record<string, unknown>> {
  return submitDocumentCommand(
    projectPath,
    DocumentCommand.AcceptSessionSuggestion,
    {
      suggestion_id: suggestionId,
      ...(options.takeIndex === undefined
        ? {}
        : { take_index: options.takeIndex }),
      override_audio_checks: options.overrideAudioChecks ?? false,
    },
  );
}

/** Skip a pending staged record session; its sources stay registered. */
export async function skipSessionSuggestionCommand(
  projectPath: string,
  suggestionId: string,
): Promise<Record<string, unknown>> {
  return submitDocumentCommand(
    projectPath,
    DocumentCommand.SkipSessionSuggestion,
    { suggestion_id: suggestionId },
  );
}

/** Pick the take Accept places for a pending replace. */
export async function selectSessionTakeCommand(
  projectPath: string,
  suggestionId: string,
  takeIndex: number,
): Promise<Record<string, unknown>> {
  return submitDocumentCommand(projectPath, DocumentCommand.SelectSessionTake, {
    suggestion_id: suggestionId,
    take_index: takeIndex,
  });
}

/** The names shown when a rename began; the host refuses the rename once they are others. */
export type TrackNamesSeen = { label?: string; speaker?: string };

export async function setTrackMetaCommand(
  projectPath: string,
  trackId: string,
  opts: { label?: string; role?: string; speaker?: string },
  seen?: TrackNamesSeen,
): Promise<Record<string, unknown>> {
  return submitDocumentCommand(projectPath, DocumentCommand.SetTrackMeta, {
    track_id: trackId,
    ...opts,
    ...(seen && { expected: seen }),
  });
}

export async function setTrackFaderCommand(
  projectPath: string,
  trackId: string,
  faderDb: number,
): Promise<Record<string, unknown>> {
  return submitDocumentCommand(projectPath, DocumentCommand.SetTrackFader, {
    track_id: trackId,
    fader_db: faderDb,
  });
}

/** Sets the episode's Longest automatic join fade; null returns it to the app default. */
export async function setJoinFadeLimitCommand(
  projectPath: string,
  ms: number | null,
): Promise<Record<string, unknown>> {
  return submitDocumentCommand(projectPath, DocumentCommand.SetJoinFadeLimit, {
    ms,
  });
}

export async function setAgentReviewCommand(
  projectPath: string,
  mode: "off" | "required",
): Promise<Record<string, unknown>> {
  return submitDocumentCommand(projectPath, DocumentCommand.SetAgentReview, {
    mode,
  });
}

export async function setTrackMuteCommand(
  projectPath: string,
  trackId: string,
  muted: boolean,
  moreTrackIds?: readonly string[],
): Promise<Record<string, unknown>> {
  return submitDocumentCommand(projectPath, DocumentCommand.SetTrackMute, {
    track_id: trackId,
    muted,
    ...(moreTrackIds?.length ? { track_ids: [...moreTrackIds] } : {}),
  });
}

export async function removeTrackCommand(
  projectPath: string,
  trackId: string,
): Promise<Record<string, unknown>> {
  return submitDocumentCommand(projectPath, DocumentCommand.RemoveTrack, {
    track_id: trackId,
  });
}

/** Give everything on one track of a speaker split to another one of it; one undo step. */
export async function mergeSpeakerLaneCommand(
  projectPath: string,
  fromLane: string,
  toLane: string,
): Promise<Record<string, unknown>> {
  return submitDocumentCommand(projectPath, DocumentCommand.MergeSpeakerLane, {
    from_lane: fromLane,
    to_lane: toLane,
  });
}

/** Cut a room-tone bed for the track from its own quiet stretch; one undo step. */
export async function extractRoomToneBedCommand(
  projectPath: string,
  trackId: string,
): Promise<RoomToneBedOutcome> {
  return roomToneBedOutcome(
    await submitDocumentCommand(
      projectPath,
      DocumentCommand.ExtractRoomToneBed,
      { track_id: trackId },
    ),
    "extracted",
  );
}

/** Take the track's extracted bed off (a recorded bed stays); one undo step. */
export async function clearExtractedRoomToneBedCommand(
  projectPath: string,
  trackId: string,
): Promise<RoomToneBedOutcome> {
  return roomToneBedOutcome(
    await submitDocumentCommand(
      projectPath,
      DocumentCommand.ClearExtractedRoomToneBed,
      { track_id: trackId },
    ),
    "cleared",
  );
}

export type ReplaceRoomToneBedArgs = {
  sessionId: string;
  participantId: string;
  trackId?: string;
};

export async function replaceRoomToneBedCommand(
  projectPath: string,
  args: ReplaceRoomToneBedArgs,
): Promise<RoomToneBedOutcome> {
  return roomToneBedOutcome(
    await submitDocumentCommand(
      projectPath,
      DocumentCommand.ReplaceRoomToneBed,
      {
        session_id: args.sessionId,
        participant_id: args.participantId,
        ...(args.trackId ? { track_id: args.trackId } : {}),
      },
    ),
    "replaced",
  );
}

export type KeepRoomToneBedArgs = {
  sessionId: string;
  participantId: string;
};

export async function keepRoomToneBedCommand(
  projectPath: string,
  args: KeepRoomToneBedArgs,
): Promise<RoomToneBedOutcome> {
  return roomToneBedOutcome(
    await submitDocumentCommand(projectPath, DocumentCommand.KeepRoomToneBed, {
      session_id: args.sessionId,
      participant_id: args.participantId,
    }),
    "kept",
  );
}

export async function reorderTrackCommand(
  projectPath: string,
  trackId: string,
  index: number,
): Promise<Record<string, unknown>> {
  return submitDocumentCommand(projectPath, DocumentCommand.ReorderTrack, {
    track_id: trackId,
    index,
  });
}
