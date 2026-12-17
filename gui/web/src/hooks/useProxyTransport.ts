import {
  useEffect,
  useEffectEvent,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  isFrozenReviewKey,
  loadProxyManifest,
  NETWORK_ERROR_CODE,
} from "../api";
import { cachedFetchArrayBuffer, pruneLinkAudio } from "../audio/chunkCache";
import { installTransportE2eHook } from "../audio/e2eTransportHook";
import { bindPlaybackClock } from "../audio/playbackClock";
import { bindPlaybackMeterSource } from "../audio/playbackMeterSource";
import { leavePlaybackSession } from "../audio/playbackSession";
import { ProxyEngine } from "../audio/proxyEngine";
import {
  chunkRefKey,
  type ImmutableChunkRef,
  LegacyProxyOccurrencesError,
  manifestChunkRefs,
  type ProxyManifest,
  type ProxyManifestMode,
  parseProxyManifest,
  projectProxyBasis,
  proxyArtifactKey,
  proxyBasisKey,
  proxyClipsByTrack,
} from "../audio/proxyMath";
import { TransportUnavailableError } from "../audio/transport/transportNode";
import {
  isLocalOriginProject,
  recoverDocument,
} from "../document/applyDocumentUpdate";
import { hasDocumentDrafts } from "../document/pendingDrafts";
import {
  loadOfflineSnapshot,
  mergeOfflineSnapshot,
} from "../services/offlineQueue/offlineStore";
import { isShareProjectKey, shareTokenFromKey } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { documentActivityBusy } from "../state/documentSendOrder";
import { useHostBackCount } from "../state/hostReach";
import {
  noteGuestManifestUpdating,
  useLiveReviewSync,
} from "../state/liveReviewSync";
import { setProxyPitchStretchAvailable } from "../state/playbackSpeed";
import { reportStorageFailure, reportStorageOk } from "../state/storageHealth";
import { pauseFromSystem } from "../state/systemPlayhead";
import { transportAvailability } from "../state/transportAvailability";
import type { FeedbackToast } from "../state/types";
import { useDaw } from "../state/useDaw";
import type { ProjectView } from "../types/project";
import {
  ApiError,
  errorMessage,
  PROXY_ARTIFACT_DAMAGED_CODE,
} from "../utils/apiError";
import { audioContextCtor } from "../utils/audio";
import {
  RECONNECT_FOR_SAVED_AUDIO,
  SHARED_AUDIO_UNAVAILABLE,
  transportUnavailableMessage,
} from "../utils/audioErrorLabel";
import { sortedVolumePoints } from "../utils/envelopes";
import { projectHasSourceAudio } from "../utils/projectMedia";
import { isSavedCopyFresh } from "../utils/savedCopyAge";
import { toastCopy } from "../utils/toastCatalog";

function noop(): void {}

function hasActionableToast(toast: FeedbackToast | null): boolean {
  return (
    toast !== null &&
    (toast.undo !== null ||
      toast.reverse !== null ||
      toast.reopen !== undefined ||
      toast.action !== null ||
      toast.gesture)
  );
}

function audibleSnapshotKey(
  project: ProjectView,
  clipsByTrack: Readonly<Record<string, readonly unknown[]>>,
  volumeByTrack: Readonly<Record<string, readonly unknown[]>>,
): string {
  return JSON.stringify([
    clipsByTrack,
    volumeByTrack,
    project.tracks.map((track) => [
      track.id,
      track.gain_db,
      track.fader_db ?? 0,
      track.muted,
    ]),
  ]);
}

const WAITING_FOR_SNAPSHOT =
  "Audio is waiting for a matching project snapshot.";

const MISMATCH_GRACE_MS = 10_000;

/** An audition stops where it was asked to, or at the episode end if that comes first. */
function finishAudition(atSec: number): void {
  const state = useDawStore.getState();
  state.setPlayheadSec(atSec);
  state.setIsPlaying(false);
  state.clearSessionRegion();
}

/**
 * Host + guest timeline proxy transport: the signed-rate transport worklet over
 * source-clock chunks (`edited` for Full mix/FX stems, `original` for Original).
 * Returns true while the proxy owns timeline playback. Frozen reviews and owned
 * source previews yield playback to HTMLAudio without discarding the ready proxy engine.
 */
export function useProxyTransport(): boolean {
  const {
    project,
    projectPath,
    projectEpoch,
    isPlaying,
    auditionMode,
    sourcePreview,
    playbackRate,
    playheadSec,
    playheadSeekRevision,
    setPlayheadSec,
    playUntilSec,
    viewerMute,
    soloTracks,
  } = useDaw((s) => ({
    project: s.project,
    projectPath: s.projectPath,
    projectEpoch: s.projectEpoch,
    isPlaying: s.isPlaying,
    auditionMode: s.auditionMode,
    sourcePreview: s.sourcePreview,
    playbackRate: s.playbackRate,
    playheadSec: s.playheadSec,
    playheadSeekRevision: s.playheadSeekRevision,
    setPlayheadSec: s.setPlayheadSec,
    playUntilSec: s.playUntilSec,
    viewerMute: s.viewerMute,
    soloTracks: s.soloTracks,
  }));

  const isGuest = projectPath ? isShareProjectKey(projectPath) : false;
  const proxyMode: ProxyManifestMode =
    !isGuest && auditionMode === "raw" ? "original" : "edited";
  const hasSourceAudio = project !== null && projectHasSourceAudio(project);
  const basis = useMemo(
    () => (project ? projectProxyBasis(project) : null),
    [project],
  );
  const keyOf = isGuest ? proxyArtifactKey : proxyBasisKey;
  const basisKey = basis ? keyOf(basis) : "";
  const [accepted, setAccepted] = useState<{
    path: string;
    epoch: number;
    key: string;
    mode: ProxyManifestMode;
    manifest: ProxyManifest;
  } | null>(null);
  const [refresh, setRefresh] = useState(0);
  const [engineRetry, setEngineRetry] = useState(0);
  const engineRef = useRef<ProxyEngine | null>(null);
  const requestGeneration = useRef(0);
  const recoveredRefs = useRef(new Set<string>());
  const pendingManifest = useRef<ProxyManifest | null>(null);
  const manifestByModeRef = useRef(new Map<string, ProxyManifest>());
  const acceptedKeyRef = useRef<string | null>(null);
  const ownedErrorRef = useRef<string | null>(null);
  const engineFaultRef = useRef<{ retryable: boolean } | null>(null);
  const engineScopeRef = useRef("");
  const ctxRef = useRef<{ scope: string; ctx: AudioContext } | null>(null);
  const lastAcceptedRef = useRef<ProxyManifest | null>(null);
  const prevEngineRetryRef = useRef(0);
  const rafRef = useRef<number | null>(null);
  const lastSnapshotRef = useRef<{
    project: ProjectView;
    accepted: NonNullable<typeof accepted>;
  } | null>(null);
  const lastAudibleKeyRef = useRef<string | null>(null);
  const appliedSeekRevision = useRef(playheadSeekRevision);
  const playheadSecRef = useRef(playheadSec);
  useEffect(() => {
    playheadSecRef.current = playheadSec;
  }, [playheadSec]);
  // A frozen review plays the published WAV through the audio element (#3605): the live
  // stem proxies would play the live edit, and the server refuses their manifest.
  const frozenReview = isFrozenReviewKey(projectPath);
  const shareToken =
    isGuest && !frozenReview ? shareTokenFromKey(projectPath) : null;
  const hostBackCount = useHostBackCount(shareToken);
  const liveWsConnected = useLiveReviewSync(shareToken).wsConnected;
  const ownsTimeline =
    !!projectPath && !frozenReview && sourcePreview === null && hasSourceAudio;
  const active =
    accepted !== null &&
    accepted.path === projectPath &&
    accepted.epoch === projectEpoch &&
    (isGuest || accepted.key === basisKey);
  const timelineActive = active && sourcePreview === null;

  const block = useEffectEvent((error: unknown): void => {
    const state = useDawStore.getState();
    const engine = engineRef.current;
    if (
      engine &&
      acceptedKeyRef.current !== null &&
      state.isPlaying &&
      !state.sourcePreview &&
      state.playheadSeekRevision === appliedSeekRevision.current
    )
      state.setPlayheadSec(engine.pause(), "playback");
    else engine?.pause();
    if (!state.sourcePreview) state.setIsPlaying(false);
    const message = errorMessage(error, WAITING_FOR_SNAPSHOT);
    ownedErrorRef.current = message;
    state.setAudioError(message);
    manifestByModeRef.current.clear();
    acceptedKeyRef.current = null;
    setAccepted(null);
  });

  const blockLiveGuest = useEffectEvent((error: unknown): void => {
    const state = useDawStore.getState();
    const wasPlaying =
      isGuest &&
      acceptedKeyRef.current !== null &&
      state.isPlaying &&
      state.sourcePreview === null;
    block(error);
    if (wasPlaying)
      state.announceStatus(toastCopy("playback.pausedEpisodeChanged"));
  });

  const handleFailure = useEffectEvent(
    (error: unknown, ref: ImmutableChunkRef | null) => {
      const state = useDawStore.getState();
      if (
        state.projectPath !== projectPath ||
        state.projectEpoch !== projectEpoch
      )
        return;
      if (error instanceof TransportUnavailableError) {
        engineFaultRef.current = {
          retryable:
            error.reason !== "unsupported" &&
            error.reason !== "node-construct-failed",
        };
        block(new Error(transportUnavailableMessage(error), { cause: error }));
        return;
      }
      const code = error instanceof ApiError ? error.code : null;
      block(
        ref && code === NETWORK_ERROR_CODE
          ? new Error("Failed to load audio", { cause: error })
          : error,
      );
      if (ref && code === "proxy_generation_unavailable") {
        const key = chunkRefKey(ref);
        if (recoveredRefs.current.has(key)) return;
        recoveredRefs.current.add(key);
        pendingManifest.current = null;
        lastAcceptedRef.current = null;
        manifestByModeRef.current.delete(
          `${projectPath}|${projectEpoch}|${basisKey}|${proxyMode}`,
        );
        setRefresh((value) => value + 1);
      }
    },
  );

  const handleEnded = useEffectEvent(
    (endSec: number, edge: "start" | "end") => {
      const state = useDawStore.getState();
      if (
        state.projectPath !== projectPath ||
        state.projectEpoch !== projectEpoch ||
        state.sourcePreview ||
        !state.isPlaying
      )
        return;
      if (edge === "start") {
        if (state.playUntilSec != null) finishAudition(0);
        else pauseFromSystem(0);
        return;
      }
      if (state.playUntilSec != null) {
        finishAudition(Math.min(state.playUntilSec, endSec));
        return;
      }
      pauseFromSystem(endSec);
    },
  );

  const handleSinkStopped = useEffectEvent(() => {
    if (engineRef.current) pauseFromSystem(engineRef.current.pause());
  });

  const handleSystemPlay = useEffectEvent(() => {
    const state = useDawStore.getState();
    const current =
      state.projectPath === projectPath && state.projectEpoch === projectEpoch;
    if (
      current &&
      !state.sourcePreview &&
      transportAvailability(state).togglePlay === undefined
    ) {
      if (!state.isPlaying) state.setIsPlaying(true);
      return;
    }
    leavePlaybackSession();
  });

  const handlePitchStretchAvailability = useEffectEvent(
    (available: boolean) => {
      const state = useDawStore.getState();
      if (
        state.projectPath !== projectPath ||
        state.projectEpoch !== projectEpoch
      )
        return;
      setProxyPitchStretchAvailable(available);
    },
  );

  // A blocked proxy (a failed chunk fetch, a missing manifest) leaves nothing to retry it,
  // so a second Play would show Pause over a frozen playhead. Each Play after a block asks
  // for a fresh acceptance; if that fails again, block() stops playback with the error.
  const retryBlockedProxy = useEffectEvent((): void => {
    if (!ownsTimeline) return;
    if (isPlaying) void ctxRef.current?.ctx.resume().catch(noop);
    if (engineFaultRef.current?.retryable) {
      acceptedKeyRef.current = null;
      setAccepted(null);
      setEngineRetry((value) => value + 1);
      setRefresh((value) => value + 1);
      return;
    }
    if (active || ownedErrorRef.current === null) return;
    if (!engineRef.current) {
      useDawStore.getState().setIsPlaying(false);
      return;
    }
    setRefresh((value) => value + 1);
  });
  useEffect(() => {
    if (isPlaying) retryBlockedProxy();
  }, [isPlaying]);

  const resyncAfterReconnect = useEffectEvent((): void => {
    if (!ownsTimeline || !shareToken || active) return;
    if (ownedErrorRef.current === null || engineFaultRef.current !== null)
      return;
    if (!engineRef.current) return;
    setRefresh((value) => value + 1);
  });

  useEffect(() => {
    if (hostBackCount > 0) resyncAfterReconnect();
  }, [hostBackCount]);

  useEffect(() => {
    if (liveWsConnected === true) resyncAfterReconnect();
  }, [liveWsConnected]);

  useEffect(() => {
    if (!shareToken) return;
    const onOnline = () => resyncAfterReconnect();
    window.addEventListener("online", onOnline);
    return () => window.removeEventListener("online", onOnline);
  }, [shareToken]);

  useLayoutEffect(() => {
    if (
      !isGuest &&
      accepted &&
      accepted.path === projectPath &&
      accepted.epoch === projectEpoch &&
      accepted.key !== basisKey
    ) {
      const state = useDawStore.getState();
      const wasPlaying = state.isPlaying && state.sourcePreview === null;
      block(new Error(WAITING_FOR_SNAPSHOT));
      if (wasPlaying)
        state.announceStatus(toastCopy("playback.pausedEpisodeChanged"));
    }
  }, [accepted, isGuest, projectPath, projectEpoch, basisKey]);

  useEffect(() => {
    if (!projectPath || frozenReview || !hasSourceAudio) {
      engineScopeRef.current = "";
      return;
    }
    let disposed = false;
    const scope = `${projectPath}|${projectEpoch}`;
    const retrying = engineScopeRef.current === scope;
    engineScopeRef.current = scope;
    acceptedKeyRef.current = null;
    if (!retrying) {
      ownedErrorRef.current = null;
      manifestByModeRef.current.clear();
    }
    engineFaultRef.current = null;
    recoveredRefs.current.clear();
    pendingManifest.current = null;
    const rebuilt = prevEngineRetryRef.current !== engineRetry;
    prevEngineRetryRef.current = engineRetry;
    if (!retrying) lastAcceptedRef.current = null;
    else if (rebuilt) pendingManifest.current = lastAcceptedRef.current;
    let removeE2eHook: () => void = noop;
    try {
      const Ctx = audioContextCtor();
      if (!Ctx) throw new Error("Web Audio unavailable");
      const held = ctxRef.current;
      let ctx: AudioContext;
      if (held && held.scope === scope && held.ctx.state !== "closed") {
        ctx = held.ctx;
      } else {
        held?.ctx.close().catch(noop);
        ctx = new Ctx();
        ctxRef.current = { scope, ctx };
      }
      engineRef.current = new ProxyEngine(
        ctx,
        (ref, io) =>
          cachedFetchArrayBuffer(projectPath, ref, {
            signal: io.signal,
            onProgress: io.progress,
          }),
        {
          onFailure: (error, ref) => handleFailure(error, ref),
          onEnded: (endSec, edge) => handleEnded(endSec, edge),
          onSinkStopped: () => handleSinkStopped(),
          onSystemPlay: () => handleSystemPlay(),
          onPitchStretchAvailability: (available) =>
            handlePitchStretchAvailability(available),
        },
      );
      engineRef.current.setPlaybackRate(useDawStore.getState().playbackRate);
      removeE2eHook = installTransportE2eHook(engineRef.current);
    } catch (error) {
      queueMicrotask(() => {
        const state = useDawStore.getState();
        if (
          !disposed &&
          state.projectPath === projectPath &&
          state.projectEpoch === projectEpoch
        )
          block(error);
      });
    }
    return () => {
      disposed = true;
      requestGeneration.current += 1;
      removeE2eHook();
      engineRef.current?.dispose();
      engineRef.current = null;
      pendingManifest.current = null;
      lastSnapshotRef.current = null;
      lastAudibleKeyRef.current = null;
    };
  }, [projectPath, projectEpoch, frozenReview, hasSourceAudio, engineRetry]);

  useEffect(
    () => () => {
      const held = ctxRef.current;
      ctxRef.current = null;
      held?.ctx.close().catch(noop);
    },
    [projectPath, projectEpoch, frozenReview, hasSourceAudio],
  );

  useEffect(() => {
    const project = useDawStore.getState().project;
    if (!projectPath || frozenReview || !project || !hasSourceAudio) return;
    const generation = ++requestGeneration.current;
    const current = () => {
      const state = useDawStore.getState();
      return (
        generation === requestGeneration.current &&
        state.projectPath === projectPath &&
        state.projectEpoch === projectEpoch &&
        state.project !== null &&
        keyOf(projectProxyBasis(state.project)) === basisKey
      );
    };
    const modeCacheKey = `${projectPath}|${projectEpoch}|${basisKey}|${proxyMode}`;
    let markedUpdating = false;
    const setUpdating = (updating: boolean) => {
      if (!shareToken || markedUpdating === updating) return;
      markedUpdating = updating;
      noteGuestManifestUpdating(shareToken, updating);
    };
    let mismatchTimer: ReturnType<typeof setTimeout> | null = null;
    void (async () => {
      try {
        if (!engineRef.current) return;
        let cachedFallback = false;
        const cachedModeManifest = manifestByModeRef.current.get(modeCacheKey);
        let manifest =
          cachedModeManifest ??
          (pendingManifest.current &&
          (pendingManifest.current.mode ?? "edited") === proxyMode
            ? pendingManifest.current
            : null);
        if (!manifest || keyOf(manifest.project_basis) !== basisKey) {
          setUpdating(true);
          try {
            const raw = await loadProxyManifest(projectPath, proxyMode);
            if (!current()) return;
            if (raw === null) throw new Error("Audio proxy is unavailable.");
            manifest = parseProxyManifest(raw);
          } catch (error) {
            if (!current()) return;
            const token = shareTokenFromKey(projectPath);
            const snapshot = token ? await loadOfflineSnapshot(token) : null;
            if (!current()) return;
            if (!snapshot?.manifest || !isSavedCopyFresh(snapshot.saved_at)) {
              if (
                token &&
                error instanceof ApiError &&
                error.code === PROXY_ARTIFACT_DAMAGED_CODE
              )
                throw new Error(SHARED_AUDIO_UNAVAILABLE);
              throw error;
            }
            try {
              manifest = parseProxyManifest(snapshot.manifest);
            } catch (savedError) {
              if (savedError instanceof LegacyProxyOccurrencesError)
                throw new Error(RECONNECT_FOR_SAVED_AUDIO);
              throw savedError;
            }
            cachedFallback = true;
          }
        }
        if (!current()) return;
        const matched = keyOf(manifest.project_basis) === basisKey;
        if (!matched && !cachedFallback) {
          pendingManifest.current = manifest;
          if (isGuest && acceptedKeyRef.current !== null)
            mismatchTimer = setTimeout(() => {
              if (!current()) return;
              blockLiveGuest(new Error(WAITING_FOR_SNAPSHOT));
              setUpdating(false);
            }, MISMATCH_GRACE_MS);
          await recoverDocument();
          if (!current()) return;
        }
        if (!matched) {
          if (mismatchTimer !== null) return;
          throw new Error(WAITING_FOR_SNAPSHOT);
        }
        if (!current()) return;
        const displayed = useDawStore.getState().project;
        if (!displayed) return;
        const outputIds = new Set(displayed.tracks.map((track) => track.id));
        if (
          Object.values(manifest.occurrences).some(
            (binding) => !outputIds.has(binding.outputTrackId),
          )
        )
          throw new Error("Invalid proxy output track.");
        pendingManifest.current = null;
        lastAcceptedRef.current = manifest;
        manifestByModeRef.current.set(modeCacheKey, manifest);
        acceptedKeyRef.current = basisKey;
        setAccepted({
          path: projectPath,
          epoch: projectEpoch,
          key: basisKey,
          mode: proxyMode,
          manifest,
        });
        if (engineFaultRef.current === null) {
          const state = useDawStore.getState();
          if (state.audioError === ownedErrorRef.current)
            state.setAudioError(null);
          ownedErrorRef.current = null;
        }
        const token = shareTokenFromKey(projectPath);
        if (token && !cachedFallback) {
          void mergeOfflineSnapshot(
            token,
            { project: displayed, manifest },
            {
              matchesSavedProject: (saved) => {
                try {
                  return (
                    keyOf(projectProxyBasis(saved as ProjectView)) === basisKey
                  );
                } catch {
                  return false;
                }
              },
            },
          )
            .then(
              (written) => {
                if (written) reportStorageOk("snapshot");
                if (written && current())
                  return pruneLinkAudio(token, manifestChunkRefs(manifest));
              },
              (error: unknown) => reportStorageFailure("snapshot", error),
            )
            .catch(() => undefined);
        }
      } catch (error) {
        if (current()) blockLiveGuest(error);
      } finally {
        // A live guest waiting out an artifact mismatch stays "updating" until
        // the key resolves, the grace timer blocks, or the effect re-runs.
        if (generation === requestGeneration.current && mismatchTimer === null)
          setUpdating(false);
      }
    })();
    return () => {
      if (mismatchTimer !== null) clearTimeout(mismatchTimer);
      requestGeneration.current += 1;
      setUpdating(false);
    };
  }, [
    projectPath,
    projectEpoch,
    basisKey,
    proxyMode,
    hasSourceAudio,
    refresh,
    frozenReview,
    shareToken,
    isGuest,
    keyOf,
  ]);

  useEffect(() => {
    if (!active || !project || !accepted) return;
    if (accepted.key !== basisKey) return;
    const prev = lastSnapshotRef.current;
    const layoutUpdate =
      prev !== null &&
      prev.accepted.path === accepted.path &&
      prev.accepted.epoch === accepted.epoch &&
      (prev.project !== project || prev.accepted !== accepted);
    lastSnapshotRef.current = { project, accepted };
    const clipsByTrack = proxyClipsByTrack(project, accepted.manifest);
    const volumeByTrack = Object.fromEntries(
      project.tracks.map((track) => [
        track.id,
        sortedVolumePoints(project.envelopes, track.id),
      ]),
    );
    const nextAudibleKey = audibleSnapshotKey(
      project,
      clipsByTrack,
      volumeByTrack,
    );
    const audibleChanged =
      layoutUpdate &&
      lastAudibleKeyRef.current !== null &&
      lastAudibleKeyRef.current !== nextAudibleKey;
    lastAudibleKeyRef.current = nextAudibleKey;
    const snap = {
      manifest: accepted.manifest,
      clipsByTrack,
      tracks: project.tracks,
      volumeByTrack,
      durationSec: project.timeline_duration_sec ?? Number.POSITIVE_INFINITY,
      playUntilSec: sourcePreview === null ? playUntilSec : null,
    };
    const state = useDawStore.getState();
    const anchoredSeekSec =
      layoutUpdate &&
      state.isPlaying &&
      state.sourcePreview === null &&
      appliedSeekRevision.current !== state.playheadSeekRevision
        ? state.playheadSec
        : undefined;
    if (anchoredSeekSec !== undefined) {
      appliedSeekRevision.current = state.playheadSeekRevision;
      engineRef.current?.setSnapshot(snap, { seekSec: anchoredSeekSec });
    } else {
      engineRef.current?.setSnapshot(snap);
    }
    if (
      audibleChanged &&
      isGuest &&
      !frozenReview &&
      state.isPlaying &&
      state.sourcePreview === null &&
      !isLocalOriginProject(project) &&
      !hasDocumentDrafts() &&
      !documentActivityBusy(projectPath) &&
      !hasActionableToast(state.feedbackToast)
    ) {
      state.announceStatus(toastCopy("playback.episodeUpdated"));
    }
  }, [
    project,
    projectPath,
    accepted,
    active,
    playUntilSec,
    sourcePreview,
    isGuest,
    frozenReview,
    basisKey,
  ]);

  useEffect(() => {
    engineRef.current?.setPlaybackRate(playbackRate);
  }, [playbackRate, active]);

  useEffect(() => {
    engineRef.current?.setSolo(soloTracks);
  }, [soloTracks, active]);

  useEffect(() => {
    engineRef.current?.setListenMute(viewerMute);
  }, [viewerMute, active]);

  useEffect(() => {
    const engine = engineRef.current;
    if (!engine || !active) {
      return;
    }
    if (!timelineActive) {
      engine.pause();
      return;
    }
    let cancelled = false;
    if (isPlaying) {
      engine.play(playheadSecRef.current);
      const tick = () => {
        const state = useDawStore.getState();
        if (
          cancelled ||
          !state.isPlaying ||
          state.sourcePreview ||
          state.playheadSeekRevision !== appliedSeekRevision.current
        ) {
          return;
        }
        const t = engine.currentTimeSec();
        setPlayheadSec(t, "playback");
        rafRef.current = requestAnimationFrame(tick);
      };
      rafRef.current = requestAnimationFrame(tick);
    } else {
      // Keep the store playhead (Stop may have rewound it); the seek effect
      // below moves the paused engine there.
      engine.pause();
      if (rafRef.current != null) {
        cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
    }
    return () => {
      cancelled = true;
      if (rafRef.current != null) {
        cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
    };
  }, [isPlaying, active, timelineActive, setPlayheadSec]);

  useEffect(() => {
    const engine = engineRef.current;
    if (!engine || !active) {
      return;
    }
    if (!isPlaying || appliedSeekRevision.current !== playheadSeekRevision) {
      engine.seek(playheadSec);
      appliedSeekRevision.current = playheadSeekRevision;
    }
  }, [playheadSec, playheadSeekRevision, active, isPlaying]);

  useEffect(() => {
    if (!timelineActive) return;
    // Null while a store seek is pending: the engine still reports the pre-seek time.
    return bindPlaybackClock(() =>
      useDawStore.getState().projectPath === projectPath &&
      !useDawStore.getState().sourcePreview &&
      useDawStore.getState().isPlaying &&
      useDawStore.getState().playheadSeekRevision ===
        appliedSeekRevision.current &&
      rafRef.current != null
        ? (engineRef.current?.currentTimeSec() ?? null)
        : null,
    );
  }, [timelineActive, projectPath]);

  useEffect(() => {
    if (!timelineActive) return;
    return bindPlaybackMeterSource({
      read: (trackId) =>
        useDawStore.getState().sourcePreview
          ? null
          : (engineRef.current?.readTrackFrame(trackId) ?? null),
    });
  }, [timelineActive]);

  return ownsTimeline;
}
