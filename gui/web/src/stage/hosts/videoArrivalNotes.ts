import { formatBytes } from "../../models";
import type { RecordSnapshot, VideoArrival } from "../../record";
import { participantName, videoLeftOf } from "../../record";

type Note = { readonly key: string; readonly text: string };

export type VideoArrivalNotes = {
  /** What the rows show; an amount in one can grow, so none is read aloud. */
  readonly rows: readonly (Note & { readonly quiet: true })[];
  /** What is read aloud, as it appears: once for a guest whose video starts to come in, and each time one stops. */
  readonly spoken: readonly Note[];
};

const KEEP_OPEN = "Keep this page open.";

function listed(names: readonly string[]): string {
  const last = names.at(-1) ?? "";
  return names.length > 1
    ? `${names.slice(0, -1).join(", ")} and ${last}`
    : last;
}

/** One line for all the camera video on its way to this page, and one for each guest's that stopped (#6041). */
export function videoArrivalNotes(
  arrivals: readonly VideoArrival[],
  snapshot: RecordSnapshot | null,
): VideoArrivalNotes {
  const people = arrivals.flatMap((arrival) => {
    const person = snapshot?.participants.find(
      (p) => p.participant_id === arrival.participantId,
    );
    if (!snapshot || !person) return [];
    const left = videoLeftOf(snapshot, person.participant_id);
    return [{ ...arrival, name: participantName(person), left: left ?? 0 }];
  });
  const rows: VideoArrivalNotes["rows"][number][] = [];
  const spoken: Note[] = [];
  const arriving = people.filter((row) => row.state === "arriving");
  if (arriving.length > 0) {
    const names = arriving.map((row) => row.name);
    const subject =
      names.length === 1
        ? `${listed(names)}'s video is`
        : `Video from ${listed(names)} is`;
    const bytes = arriving.reduce((sum, row) => sum + row.bytes, 0);
    const soFar = bytes > 0 ? `, ${formatBytes(bytes)} so far` : "";
    // While a take runs, more is on its way than their pages can say. A segment counts whole until it is here.
    const left = arriving.map((row) => row.left);
    const toGo =
      snapshot?.state === "stopped" && left.every((each) => each > 0)
        ? `, up to ${formatBytes(left.reduce((sum, each) => sum + each, 0))} to go`
        : "";
    rows.push({
      key: "video-arriving",
      text: `${subject} coming in${soFar}${toGo}. ${KEEP_OPEN}`,
      quiet: true,
    });
  }
  for (const { participantId, name, again } of arriving) {
    if (again) continue;
    spoken.push({
      key: `video-arriving-${participantId}`,
      text: `${name}'s video is coming in. ${KEEP_OPEN}`,
    });
  }
  for (const { participantId, name, bytes, state, diskFull } of people) {
    if (state !== "stopped") continue;
    const soFar = bytes > 0 ? ` after ${formatBytes(bytes)}` : "";
    const text = diskFull
      ? `${name}'s video stopped coming in${soFar} because this computer is out of space. Free up some space and it goes on by itself.`
      : `${name}'s video stopped coming in${soFar}. The rest is still on ${name}'s device, and it goes on when their page is open in the room.`;
    const key = `video-stopped-${participantId}`;
    rows.push({ key, text, quiet: true });
    spoken.push({ key, text });
  }
  return { rows, spoken };
}
