import { isShareProjectKey } from "../shareMode";
import { apiFetch, HOST_KEY } from "./http";

/** Adds no more audio from a removed guest of this session. It can't be undone. */
export async function refuseRemovedAudio(
  projectPath: string,
  sessionId: string,
  participantId: string,
): Promise<void> {
  if (isShareProjectKey(projectPath)) {
    throw new Error("Recording recovery is host-only");
  }
  await apiFetch(
    HOST_KEY,
    {
      host: `/api/record/sessions/${encodeURIComponent(sessionId)}/refuse-removed-audio`,
    },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        path: projectPath,
        participant_id: participantId,
      }),
    },
  );
}
