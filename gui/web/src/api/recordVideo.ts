import { isShareProjectKey } from "../shareMode";
import type {
  RecordVideoAddResponse,
  RecordVideoDeleteResponse,
  RecordVideoRevealResponse,
} from "../types/api.generated";
import { apiFetch, HOST_KEY } from "./http";

/** One held camera video segment of a person in a session. */
export type VideoSegmentRef = { take_index: number; segment_index: number };

async function onHeldVideo<T>(
  action: "add" | "delete" | "reveal",
  projectPath: string,
  sessionId: string,
  participantId: string,
  body: Record<string, unknown>,
): Promise<T> {
  if (isShareProjectKey(projectPath)) {
    throw new Error("Recording recovery is host-only");
  }
  const res = await apiFetch(
    HOST_KEY,
    {
      host: `/api/record/sessions/${encodeURIComponent(sessionId)}/video/${action}`,
    },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        path: projectPath,
        participant_id: participantId,
        ...body,
      }),
    },
  );
  return (await res.json()) as T;
}

/** Puts held camera video on the timeline. */
export function addRecordVideo(
  projectPath: string,
  sessionId: string,
  participantId: string,
  segments: readonly VideoSegmentRef[],
): Promise<RecordVideoAddResponse> {
  return onHeldVideo("add", projectPath, sessionId, participantId, {
    segments,
  });
}

/** Deletes held camera video the project does not use. It can't be undone. */
export function deleteRecordVideo(
  projectPath: string,
  sessionId: string,
  participantId: string,
  segments: readonly VideoSegmentRef[],
): Promise<RecordVideoDeleteResponse> {
  return onHeldVideo("delete", projectPath, sessionId, participantId, {
    segments,
  });
}

/** Shows one held file in this computer's file manager. */
export function revealRecordVideo(
  projectPath: string,
  sessionId: string,
  participantId: string,
  segment: VideoSegmentRef,
): Promise<RecordVideoRevealResponse> {
  return onHeldVideo("reveal", projectPath, sessionId, participantId, segment);
}
