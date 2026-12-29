/**
 * What the open room says about camera video, from the session feed. The host's
 * own is written into the project, never sent, and the camera panel says how it
 * stands between takes (during a take it says neither progress nor failure), so
 * it shows here only for why it waits or was not kept.
 */
import type { SessionVideo } from "../types/api.generated";
import { HOST_PARTICIPANT_ID } from "./participantPresence";
import { recoveryName } from "./recoveryModel";
import {
  removedName,
  removedPersonLabel,
  sessionVideoLines,
} from "./sessionVideo";
import type { RecordSessionSummary } from "./types";

function needsAttention(video: SessionVideo): boolean {
  return (
    video.refused.some(
      (one) => one.reason !== "pending_full" || !one.may_arrive,
    ) ||
    video.failed_sec > 0 ||
    video.unfinished_sec > 0 ||
    video.held.some(
      (wait) =>
        wait.reason === "disk_full" || wait.reason === "probe_tool_missing",
    ) ||
    // A discarded take was the host's own choice.
    (video.unused ?? []).some((one) => one.kind !== "discarded")
  );
}

const stillToSend = (video: SessionVideo): boolean =>
  video.sending_sec > 0 ||
  video.refused.some((one) => one.reason === "pending_full" && one.may_arrive);

const someSent = (video: SessionVideo): boolean =>
  video.saved_sec > 0 ||
  video.arriving_sec > 0 ||
  video.held.length > 0 ||
  (video.unused ?? []).length > 0;

/** "Ava, Sam", or a count from four names on. */
function listed(names: readonly string[]): string {
  return names.length < 4 ? names.join(", ") : `${names.length} people`;
}

export type LiveVideoPerson = {
  id: string;
  /** Their name, with "(removed)" for someone the host removed. */
  shownName: string;
  lines: string[];
  attention: boolean;
};

export type LiveVideo = {
  headline: string;
  attention: boolean;
  /** Attention first; only people with something to say. */
  people: LiveVideoPerson[];
  roomNeeded: boolean;
};

function withVideo(session: RecordSessionSummary) {
  return [
    ...session.participants.map((person) => ({
      id: person.participant_id,
      name: recoveryName(person),
      label: recoveryName(person),
      video: person.video,
      removed: false,
    })),
    ...(session.removed_people ?? []).map((gone) => ({
      id: gone.participant_id,
      name: removedName(gone),
      label: removedPersonLabel(gone),
      video: gone.video,
      removed: true,
    })),
  ].flatMap(({ video, ...person }) => (video ? [{ ...person, video }] : []));
}

/** Only why the host's video waits or was not kept: the camera panel has the rest. */
function unsaidByPanel(video: SessionVideo): SessionVideo {
  return {
    ...video,
    saved_sec: 0,
    arriving_sec: 0,
    sending_sec: 0,
    failed_sec: 0,
  };
}

function headline(
  people: (ReturnType<typeof withVideo>[number] & { own: boolean })[],
  ownShown: boolean,
): string {
  const named = (test: (video: SessionVideo) => boolean) =>
    people.filter((one) => test(one.video)).map((one) => one.name);
  const [troubled, waiting, sent] = [needsAttention, stillToSend, someSent].map(
    named,
  ) as [string[], string[], string[]];
  if (troubled.length === 1) {
    const own = people.some((one) => one.own && needsAttention(one.video));
    return own ? "Check your video" : `Check ${troubled[0]}'s video`;
  }
  if (troubled.length > 1) return `Check video from ${troubled.length} people`;
  if (waiting.length > 0) return `Still to send: ${listed(waiting)}`;
  if (sent.length > 0) return `Some sent by ${listed(sent)}`;
  return ownShown || people.some((one) => one.video.not_agreed_sec > 0)
    ? "Open for details"
    : "No guest video yet";
}

/** ``null`` while the feed has not listed the room's session yet. */
export function liveVideo(session: RecordSessionSummary | null): LiveVideo {
  const unknown = {
    attention: false,
    people: [],
    roomNeeded: false,
  };
  if (!session) return { ...unknown, headline: "Checking…" };
  if (session.video_status === "unreadable") {
    return { ...unknown, headline: "Couldn't be checked" };
  }
  const found = withVideo(session).map((one) => {
    const own = one.id === HOST_PARTICIPANT_ID;
    return { ...one, own, video: own ? unsaidByPanel(one.video) : one.video };
  });
  const takes = session.takes.length;
  const people = found
    .map(({ id, label, video, removed, own }) => ({
      id,
      shownName: label,
      lines: sessionVideoLines(video, { takes, live: true, removed, own }),
      attention: needsAttention(video),
    }))
    .filter((person) => person.lines.length > 0)
    .sort((a, b) => Number(b.attention) - Number(a.attention));
  const guests = found.filter((one) => !one.own);
  return {
    headline: headline(
      // The host's own counts towards a headline only when it needs them.
      found.filter((one) => !one.own || needsAttention(one.video)),
      people.some((one) => one.id === HOST_PARTICIPANT_ID),
    ),
    attention: found.some((one) => needsAttention(one.video)),
    people,
    roomNeeded: guests.some(
      ({ video }) =>
        stillToSend(video) || video.refused.some((one) => one.may_arrive),
    ),
  };
}
