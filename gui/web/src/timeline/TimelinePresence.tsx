import {
  memo,
  useEffect,
  useEffectEvent,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { execute } from "../commands/execute";
import { isSharingPausedKey, onSharingPausedChange } from "../frozenReview";
import { useTouchCapable } from "../hooks/useTouchCapable";
import {
  isObservingClient,
  remotePlayheadSec,
  serverNowMs,
} from "../presence/followSync";
import { planGoTo } from "../presence/goToPlan";
import { selectPersonIdentities } from "../presence/personIdentity";
import {
  type PresencePerson,
  presencePeople,
} from "../presence/presencePeople";
import { sessionClientList } from "../presence/roster";
import {
  presenceIdsKey,
  useLivePresenceClients,
} from "../presence/useLivePresenceClients";
import { usePresenceViewer } from "../presence/usePresenceViewer";
import { useStableList } from "../presence/useStableList";
import { useDawStore } from "../state/dawStore";
import { laneRows } from "../system/laneMath";
import {
  Presence,
  type PresenceEditingRegionBox,
  type PresenceSelection,
} from "../system/Presence";
import {
  coveredTicks,
  presenceFlags,
  presenceHitPx,
  presenceX,
  visiblePeople,
} from "../system/presenceMath";
import { rulerStep, rulerTicks } from "../system/rulerMath";
import { useRem } from "../system/useRem";
import type { SessionClient } from "../types/session";
import { RULER_HEIGHT, SHRUNK_LANE_MIN_PX } from "../utils/layout";
import { roleBubbleUp } from "../utils/roleBubble";
import { useStableCallback } from "../utils/useStableCallback";
import {
  presenceEditingRegions,
  presenceSelections,
} from "./presenceSelections";
import { usePresenceGroup } from "./usePresenceGroup";
import { useRulerWindow } from "./useRulerWindow";

type Props = {
  /** The canvas width in px: the window never reaches past it. */
  canvasWidthPx: number;
  /** The time viewport in px: with the canvas it fixes the ruler's window. */
  viewportPx: number;
  zoomPxPerSec: number;
  /** The lanes' height in px, as the stack draws it (held steady in a drag). */
  laneHeight: number;
  /** The marker lane's height in px, as the stack draws it. */
  markerLaneHeightPx: number;
  /** The person you follow draws nothing: you already see what they see. */
  followingClientId: string | null;
};

const NO_TRACKS: never[] = [];

const personKey = (person: PresencePerson) => person.id;
const samePerson = (a: PresencePerson, b: PresencePerson) =>
  a.name === b.name &&
  a.colorIndex === b.colorIndex &&
  Object.is(a.playhead, b.playhead);
const selectionKey = (selection: PresenceSelection) => selection.id;
const sameSelection = (a: PresenceSelection, b: PresenceSelection) =>
  a.personId === b.personId &&
  a.laneId === b.laneId &&
  Object.is(a.start, b.start) &&
  Object.is(a.end, b.end) &&
  a.colorIndex === b.colorIndex;
const editingRegionKey = (region: PresenceEditingRegionBox) => region.id;
const sameEditingRegion = (
  a: PresenceEditingRegionBox,
  b: PresenceEditingRegionBox,
) =>
  a.personId === b.personId &&
  a.laneId === b.laneId &&
  Object.is(a.start, b.start) &&
  Object.is(a.end, b.end) &&
  a.colorIndex === b.colorIndex &&
  a.label === b.label;

/**
 * Announces remote departures. A join is not spoken: the host is already there
 * when the roster lands, and the line would replace the first-visit sentence
 * in the one status slot. A leave is dropped, not queued, while a role bubble
 * is up, for the same reason. The effect keys on the live ids by value, so a
 * render that only replaces client objects (a cursor or playhead move) or
 * changes an unrelated prop does not re-run it.
 */
function usePresenceAnnouncer(others: SessionClient[]): void {
  const prevRef = useRef<Set<string> | null>(null);
  const idsKey = presenceIdsKey(others);
  const announceChanges = useEffectEvent(() => {
    const ids = new Set(others.map((c) => c.client_id));
    const prev = prevRef.current;
    prevRef.current = ids;
    if (prev == null) {
      return;
    }
    for (const id of prev) {
      if (!ids.has(id)) {
        if (!roleBubbleUp()) {
          useDawStore
            .getState()
            .announceStatus("Someone left", { toast: false });
        }
      }
    }
  });
  useEffect(() => {
    announceChanges();
  }, [idsKey]);
}

/** Whether a remote playhead moves on its own: someone plays and is not riding another playhead. */
function isPlayingRemote(client: SessionClient, followed: string | null) {
  return (
    client.client_id !== followed &&
    !isObservingClient(client) &&
    client.meta?.transport?.playing === true
  );
}

/**
 * Re-renders (by returning a newer server-clock time) only while a remote playhead
 * plays, and only on a frame where one of them crosses into the next whole
 * px. The leaf draws a still playhead, so this is what keeps a playing one
 * moving between the roster's updates; with nobody playing no frame runs.
 */
function usePlayingFrame(
  others: SessionClient[],
  followed: string | null,
  durationSec: number,
  start: number,
  zoomPxPerSec: number,
): number {
  const [tickMs, setTickMs] = useState(0);
  const anyPlaying = others.some((c) => isPlayingRemote(c, followed));
  const pxKey = useEffectEvent(() => {
    const nowMs = serverNowMs();
    return others
      .filter((c) => isPlayingRemote(c, followed))
      .map((c) => {
        const sec = remotePlayheadSec(c, durationSec, nowMs);
        return sec === null ? "" : presenceX(sec, start, zoomPxPerSec);
      })
      .join(",");
  });
  useEffect(() => {
    if (!anyPlaying) return;
    let last = pxKey();
    let raf = 0;
    const tick = () => {
      const key = pxKey();
      if (key !== last) {
        last = key;
        setTickMs(serverNowMs());
      }
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [anyPlaying]);
  return tickMs;
}

/**
 * Other people's playheads and selections over the whole time column
 * (OVL-PRESENCE): the system Presence leaf in the ruler's own window, fed by
 * the session roster and the project. It owns what the leaf leaves to its
 * host: who is live (and the leave announcement), the motion of a
 * playing playhead, and each selection's lane and span.
 */
export const TimelinePresence = memo(function TimelinePresence({
  canvasWidthPx,
  viewportPx,
  zoomPxPerSec,
  laneHeight,
  markerLaneHeightPx,
  followingClientId,
}: Props) {
  const clients = useDawStore((s) => sessionClientList(s.sessionClients));
  const identities = useDawStore(selectPersonIdentities);
  const localClientId = useDawStore((s) => s.localClientId);
  const project = useDawStore((s) => s.project);
  const projectPath = useDawStore((s) => s.projectPath);
  const frozenReview = useDawStore((s) => s.frozenReview);
  const sharingPaused = useSyncExternalStore(
    onSharingPausedChange,
    () => isSharingPausedKey(projectPath),
    () => false,
  );
  const { others } = useLivePresenceClients(clients, localClientId);
  usePresenceAnnouncer(others);

  const { left, width } = useRulerWindow(canvasWidthPx, viewportPx);
  const start = left / zoomPxPerSec;
  const durationSec = project?.timeline_duration_sec ?? Number.NaN;
  const tickMs = usePlayingFrame(
    others,
    followingClientId,
    durationSec,
    start,
    zoomPxPerSec,
  );

  const nextPeople = useMemo(
    // Never older than the ticker's last frame, never older than now.
    () =>
      presencePeople(
        others,
        identities,
        durationSec,
        Math.max(tickMs, serverNowMs()),
      ),
    [others, identities, durationSec, tickMs],
  );
  // A person whose name, colour and playhead did not change keeps their object,
  // and an unchanged list keeps its array, so a cursor-only change redraws nothing.
  const people = useStableList(nextPeople, personKey, samePerson);
  // Only what a selection is drawn from, so an unrelated project edit (a
  // comment, a chapter, a mix change) does not rebuild the selections.
  const tracksOf = project?.tracks;
  const clipsOf = project?.clips;
  const envelopesOf = project?.envelopes;
  const transcriptOf = project?.transcript;
  const selectionProject = useMemo(
    () =>
      tracksOf && clipsOf && envelopesOf
        ? {
            tracks: tracksOf,
            clips: clipsOf,
            envelopes: envelopesOf,
            transcript: transcriptOf ?? null,
          }
        : null,
    [tracksOf, clipsOf, envelopesOf, transcriptOf],
  );
  const nextSelections = useMemo(
    () => presenceSelections(others, selectionProject, zoomPxPerSec),
    [others, selectionProject, zoomPxPerSec],
  );
  const selections = useStableList(nextSelections, selectionKey, sameSelection);
  const nextEditingRegions = useMemo(
    () =>
      frozenReview || sharingPaused
        ? []
        : presenceEditingRegions(others, selectionProject, zoomPxPerSec),
    [frozenReview, sharingPaused, others, selectionProject, zoomPxPerSec],
  );
  const editingRegions = useStableList(
    nextEditingRegions,
    editingRegionKey,
    sameEditingRegion,
  );
  const tracks = project?.tracks ?? NO_TRACKS;
  const host = useRef<HTMLDivElement>(null);
  const rem = useRem(host);
  const pointerKind = useDawStore((s) => s.pointerKind);
  const touchCapable = useTouchCapable();
  const hit = presenceHitPx(touchCapable ? "coarse" : pointerKind, rem);
  const flags = useMemo(
    () =>
      presenceFlags(visiblePeople(people, followingClientId), {
        start,
        pxPerSecond: zoomPxPerSec,
        width,
        hit,
        rem,
      }),
    [people, followingClientId, start, zoomPxPerSec, width, hit, rem],
  );
  const ticks = useMemo(
    () =>
      rulerTicks(
        start,
        zoomPxPerSec,
        width,
        rulerStep(zoomPxPerSec, start + width / zoomPxPerSec, rem),
        project?.timeline_duration_sec ?? 0,
        rem,
      ),
    [start, zoomPxPerSec, width, project?.timeline_duration_sec, rem],
  );
  useLayoutEffect(() => {
    const { rulerCovered, setRulerCovered } = useDawStore.getState();
    setRulerCovered(coveredTicks(ticks, flags, rem, rulerCovered));
  }, [ticks, flags, rem]);
  useLayoutEffect(
    () => () => useDawStore.getState().setRulerCovered(new Set()),
    [],
  );
  const viewer = usePresenceViewer();
  const jumpKey = others
    .filter(
      (client) =>
        planGoTo(client, viewer.caps, viewer.durationSec, viewer.stage)?.moves,
    )
    .map((client) => client.client_id)
    .join("\n");
  const jumpable = useMemo(
    () => new Set(jumpKey === "" ? [] : jumpKey.split("\n")),
    [jumpKey],
  );
  const goTo = useStableCallback((id: string) => {
    void execute("presence.goTo", { clientId: id });
  });
  const { onGroup, menu } = usePresenceGroup({
    flags,
    jumpable,
    host,
    start,
    pxPerSecond: zoomPxPerSec,
    onGoTo: goTo,
  });
  const rows = useMemo(
    () =>
      laneRows(
        tracks.map((t) => ({ id: t.id, height: laneHeight })),
        RULER_HEIGHT + markerLaneHeightPx,
        SHRUNK_LANE_MIN_PX,
      ),
    [tracks, laneHeight, markerLaneHeightPx],
  );

  return (
    <div
      ref={host}
      className="timeline-presence-window"
      style={{ insetInlineStart: left, inlineSize: width }}
    >
      <Presence
        flags={flags}
        selections={selections}
        editingRegions={editingRegions}
        rows={rows}
        followed={followingClientId}
        start={start}
        pxPerSecond={zoomPxPerSec}
        width={width}
        hit={hit}
        jumpable={jumpable}
        onGoTo={goTo}
        onGroup={onGroup}
      />
      {menu}
    </div>
  );
});
