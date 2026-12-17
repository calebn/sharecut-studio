import type { NoteItem } from "../system/notesRailModel";
import { clockText } from "../system/roomPhase";
import { MARKER_BODY } from "./liveCommentQueue";
import type { RecordSnapshot } from "./types";

export function noteItems(
  snapshot: RecordSnapshot | null,
  selfId?: string,
): NoteItem[] {
  if (!snapshot) {
    return [];
  }
  const byId = new Map(
    snapshot.participants.map((person, index) => [
      person.participant_id,
      { name: person.display_name, colorIndex: index },
    ]),
  );
  const comments = snapshot.comments ?? [];
  // Each take's clock starts at 0:00, so once the room has had a second take
  // (a saved take keeps its comments, #5637) the rail groups rows by take.
  const severalTakes =
    snapshot.take_index > 0 ||
    new Set(comments.map((comment) => comment.take_index)).size > 1;
  return comments.map((comment) => {
    const marker = comment.body === MARKER_BODY;
    const item: NoteItem = {
      id: comment.id,
      kind: marker ? "marker" : "note",
      author: byId.get(comment.author) ?? { name: comment.author },
      time: clockText(comment.recording_ms / 1000),
    };
    if (severalTakes) {
      item.take = comment.take_index + 1;
    }
    if (!marker) {
      if (selfId !== undefined) {
        item.mine = comment.author === selfId;
      }
      item.text = comment.body;
      item.visibility =
        comment.visibility ??
        (snapshot.guests_see_notes === true ? "everyone" : "hosts");
    }
    return item;
  });
}
