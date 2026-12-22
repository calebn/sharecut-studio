import type { NoteAuthor, NoteItem } from "../system/notesRailModel";
import { clockText } from "../system/roomPhase";
import { MARKER_BODY } from "./liveCommentQueue";
import { participantName } from "./participantName";
import type { RecordSnapshot } from "./types";

export function noteItems(
  snapshot: RecordSnapshot | null,
  selfId?: string,
): NoteItem[] {
  if (!snapshot) {
    return [];
  }
  const byId = new Map<string, NoteAuthor>(
    snapshot.participants.map((person, index) => [
      person.participant_id,
      {
        id: person.participant_id,
        name: participantName(person),
        colorIndex: index,
      },
    ]),
  );
  const comments = snapshot.comments ?? [];
  // Each take's clock starts at 0:00, so once the room has had a second take
  // (a saved take keeps its comments, #5637) the rail groups rows by take.
  const severalTakes =
    snapshot.take_index > 0 ||
    new Set(comments.map((comment) => comment.take_index)).size > 1;
  return comments.map((comment) => {
    const base = {
      id: comment.id,
      author: byId.get(comment.author) ?? {
        id: comment.author,
        name: comment.author,
      },
      time: clockText(comment.recording_ms / 1000),
      ...(severalTakes ? { take: comment.take_index + 1 } : {}),
      ...(typeof comment.created_ns === "number"
        ? { seq: comment.created_ns }
        : {}),
    };
    if (comment.body === MARKER_BODY) {
      return { ...base, kind: "marker" };
    }
    return {
      ...base,
      kind: "note",
      ...(selfId !== undefined ? { mine: comment.author === selfId } : {}),
      text: comment.body,
      visibility:
        comment.visibility ??
        (snapshot.guests_see_notes === true ? "everyone" : "hosts"),
    };
  });
}
