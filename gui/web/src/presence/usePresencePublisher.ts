import { useEffect, useRef } from "react";
import { playbackPositionSec } from "../audio/playbackClock";
import { selectionToWire } from "../session/wire";
import { ownHearing } from "../state/agentAudition";
import { useDawStore } from "../state/dawStore";
import { mobileModeForStage, tabForStage } from "../state/stageRoutes";
import { timelineViewportRegistry } from "../state/timelineViewportRegistry";
import type { DawStore } from "../state/types";
import type { PresenceCursor } from "../types/session";
import { timelineTimeViewportWidth } from "../utils/timelineViewport";
import { useStableCallback } from "../utils/useStableCallback";
import { selectionToEditingRegion } from "./editingRegion";
import { setPresenceCursorSink, zoomScrollToViewport } from "./followSync";
import {
  type PreviewTransportRequest,
  stagePreviewTransport,
} from "./previewTransportPublication";
import { createPresenceThrottle, type PresenceSend } from "./publisher";

type PresenceThrottle = ReturnType<typeof createPresenceThrottle>;

const KEEPALIVE_MS = 10_000;
const EDITING_IDLE_MS = 15_000;
const PRESENCE_MIN_RATE = 0.5;
const PRESENCE_MAX_RATE = 4;

export function presenceRate(rate: number): number | null {
  if (!Number.isFinite(rate) || rate === 0) return null;
  const clamped = Math.min(
    PRESENCE_MAX_RATE,
    Math.max(PRESENCE_MIN_RATE, Math.abs(rate)),
  );
  return rate < 0 ? -clamped : clamped;
}

/** Store fields the `ui` frame is built from. */
const UI_KEYS = [
  "stage",
  "reviewSection",
  "guestMode",
  "editSurface",
  "shellBreakpoint",
  "pointerKind",
  "auditionMode",
  "viewerMute",
  "soloTracks",
  "transcriptViewAnchor",
] as const satisfies readonly (keyof DawStore)[];

export function usePresencePublisher(
  send: PresenceSend | null,
  label: string,
): void {
  const throttleRef = useRef(createPresenceThrottle());
  const seqRef = useRef(1);
  const publish = useStableCallback(
    (meta: Parameters<PresenceThrottle["push"]>[0]) => {
      if (!send) return;
      const s = useDawStore.getState();
      send({
        type: "Presence",
        client_seq: seqRef.current++,
        ...(s.followingClientId
          ? {}
          : {
              // Read the live audio clock, not the store. A delayed frame
              // would otherwise publish as transport drift.
              playhead_sec:
                meta.transport?.playhead_sec ??
                (s.isPlaying
                  ? (playbackPositionSec() ?? s.playheadSec)
                  : s.playheadSec),
            }),
        label,
        meta: { display_name: label, ...meta },
      });
    },
  );

  useEffect(() => {
    const throttle = createPresenceThrottle();
    throttleRef.current = throttle;
    throttle.onSend(publish);
    return () => throttle.dispose();
  }, [publish]);

  useEffect(() => {
    if (!send) {
      return;
    }
    setPresenceCursorSink((cursor: PresenceCursor | null) => {
      throttleRef.current.push({ cursor });
    });
    return () => setPresenceCursorSink(null);
  }, [send]);

  useEffect(() => {
    if (!send) {
      return;
    }
    const id = window.setInterval(() => {
      throttleRef.current.heartbeat();
    }, KEEPALIVE_MS);
    return () => window.clearInterval(id);
  }, [send]);

  // Published from store subscriptions, not selectors: the host's app root
  // calls this hook, and a playhead or scroll tick must not re-render it.
  useEffect(() => {
    if (!send) {
      return;
    }
    let mounted = true;
    const push = (
      meta: Parameters<PresenceThrottle["push"]>[0],
      immediate = false,
    ) => throttleRef.current.push(meta, immediate);
    const publishFollowing = (s: DawStore) => {
      if (s.followingClientId) {
        push({
          following: s.followingClientId,
          transport: null,
          viewport: null,
        });
        return;
      }
      push({ following: null });
    };
    const writeTransport = (s: DawStore, immediate: boolean, seek: boolean) => {
      if (s.followingClientId) {
        return;
      }
      const rate = presenceRate(s.playbackRate);
      const live =
        s.isPlaying && !seek
          ? (playbackPositionSec() ?? s.playheadSec)
          : s.playheadSec;
      push(
        {
          transport:
            rate === null
              ? {
                  playing: false,
                  playhead_sec: live,
                  rate: presenceRate(s.chosenPlaybackRate) ?? 1,
                }
              : { playing: s.isPlaying, playhead_sec: live, rate },
        },
        immediate,
      );
    };
    const writeSettledTransport = (request: PreviewTransportRequest) => {
      const state = useDawStore.getState();
      if (mounted && state.projectEpoch === request.projectEpoch) {
        writeTransport(state, request.immediate, request.seek);
      }
    };
    const publishTransport = (s: DawStore, immediate = false, seek = false) => {
      if (s.followingClientId) return;
      if (
        !stagePreviewTransport(writeSettledTransport, {
          projectEpoch: s.projectEpoch,
          immediate,
          seek,
        })
      ) {
        writeTransport(s, immediate, seek);
      }
    };
    let editingIdleTimer: number | null = null;
    let lastEditingKey: string | null = null;
    const clearEditingIdle = () => {
      if (editingIdleTimer !== null) {
        window.clearTimeout(editingIdleTimer);
        editingIdleTimer = null;
      }
    };
    const clearEditing = (immediate = false) => {
      clearEditingIdle();
      lastEditingKey = null;
      push({ editing: null }, immediate);
    };
    const publishEditing = (s: DawStore) => {
      if (s.guestMode || s.followingClientId) {
        clearEditing();
        return;
      }
      const region = selectionToEditingRegion(s.selection, s.project);
      if (region === null) {
        clearEditing();
        return;
      }
      const nextKey = JSON.stringify(region);
      if (nextKey === lastEditingKey) return;
      lastEditingKey = nextKey;
      clearEditingIdle();
      push({ editing: region });
      editingIdleTimer = window.setTimeout(() => {
        editingIdleTimer = null;
        lastEditingKey = null;
        if (mounted) push({ editing: null });
      }, EDITING_IDLE_MS);
    };
    const publishSelection = (s: DawStore) => {
      push({ selection: selectionToWire(s.selection, s.project?.envelopes) });
      publishEditing(s);
    };
    const publishViewport = (s: DawStore) => {
      if (s.followingClientId) {
        return;
      }
      push({
        viewport: zoomScrollToViewport(
          s.scrollLeft,
          s.zoomPxPerSec,
          timelineTimeViewportWidth(
            timelineViewportRegistry.getTimelineElement(),
          ),
        ),
      });
    };
    const publishUi = (s: DawStore) => {
      // An assistant's play reaches the other tabs by itself, and only for as long as it lasts.
      const own = ownHearing(s);
      push({
        ui: {
          // A guest still publishes `comments` for its Queue (older hosts know it); a host publishes `impact`.
          tab: tabForStage(s.stage, s.guestMode ? "comments" : "impact"),
          mobile_mode:
            s.shellBreakpoint === "phone" || s.pointerKind === "coarse"
              ? mobileModeForStage(s.stage, s.editSurface)
              : null,
          transcript_anchor: s.stage === "edit" ? s.transcriptViewAnchor : null,
          audition: own.auditionMode,
          viewer_mute: Object.keys(own.viewerMute)
            .filter((k) => own.viewerMute[k])
            .sort(),
          solo: Object.keys(own.soloTracks)
            .filter((k) => own.soloTracks[k])
            .sort(),
        },
      });
    };

    const initial = useDawStore.getState();
    publishFollowing(initial);
    publishTransport(initial, true);
    publishSelection(initial);
    publishViewport(initial);
    publishUi(initial);

    const onBlur = () => clearEditing(true);
    const onVisibilityChange = () => {
      if (document.visibilityState === "hidden") clearEditing(true);
    };
    window.addEventListener("blur", onBlur);
    document.addEventListener("visibilitychange", onVisibilityChange);

    const playbackTimer = window.setInterval(() => {
      const s = useDawStore.getState();
      if (s.isPlaying) publishTransport(s);
    }, 1000);
    const unsubscribe = useDawStore.subscribe((s, prev) => {
      const followChanged = s.followingClientId !== prev.followingClientId;
      if (followChanged) {
        publishFollowing(s);
        publishEditing(s);
      }
      if (
        followChanged ||
        s.playheadSeekRevision !== prev.playheadSeekRevision ||
        (!s.isPlaying && s.playheadSec !== prev.playheadSec) ||
        s.isPlaying !== prev.isPlaying ||
        s.playbackRate !== prev.playbackRate
      ) {
        publishTransport(
          s,
          true,
          s.playheadSeekRevision !== prev.playheadSeekRevision,
        );
      }
      if (s.selection !== prev.selection) {
        publishSelection(s);
      } else if (s.selection !== null && s.project !== prev.project) {
        publishEditing(s);
      }
      if (
        followChanged ||
        s.scrollLeft !== prev.scrollLeft ||
        s.zoomPxPerSec !== prev.zoomPxPerSec
      ) {
        publishViewport(s);
      }
      if (UI_KEYS.some((key) => s[key] !== prev[key])) {
        publishUi(s);
      }
    });
    return () => {
      mounted = false;
      clearEditingIdle();
      window.removeEventListener("blur", onBlur);
      document.removeEventListener("visibilitychange", onVisibilityChange);
      unsubscribe();
      window.clearInterval(playbackTimer);
    };
  }, [send]);
}
