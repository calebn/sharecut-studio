import { useEffect, useRef } from "react";
import { audioUrl, isFrozenReviewKey, reviewVersionAtBootstrap } from "../api";
import { applyElementRate } from "../audio/elementRate";
import {
  createHostPlaybackMeterMonitor,
  type HostMeterContextBarrier,
  type HostMeterTrack,
} from "../audio/hostPlaybackMeterMonitor";
import { bindPlaybackClock } from "../audio/playbackClock";
import { bindPlaybackMeterSource } from "../audio/playbackMeterSource";
import { FOLLOW_RATE_MAX } from "../presence/followSync";
import { isShareProjectKey, shareTokenFromKey } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { pickDaw, useDaw } from "../state/useDaw";
import { TIME_EPS_SEC } from "../types/limits.generated";
import type { ClipRow, ProjectView, TrackView } from "../types/project";
import { errorMessage } from "../utils/apiError";
import {
  anySolo,
  dbToLinear,
  trackIsAudible,
  trackOutputGainDb,
} from "../utils/audio";
import { NO_PREVIEW_ERROR } from "../utils/audioErrorLabel";
import { AUDITION_STOP_EPS_SEC } from "../utils/auditionStop";
import { clipVirtualPieces, pieceTimelineEnd } from "../utils/clipTiming";
import {
  projectHasSourceAudio,
  trackHasAudioContent,
} from "../utils/projectMedia";
import {
  clipsForOriginTrack,
  coversSourceSec,
  coversTimelineSec,
  originalSourceSec,
  sourcePointToTimeline,
  sourceSecInClipToTimeline,
} from "../utils/timebase";
import { useStableCallback } from "../utils/useStableCallback";
import { useReviewVersion } from "./useReviewVersion";

const selectAudioTransportFields = pickDaw(
  "project",
  "projectPath",
  "projectEpoch",
  "playheadSec",
  "playheadSeekRevision",
  "setPlayheadSec",
  "isPlaying",
  "sourcePreview",
  "updateSourcePreview",
  "setIsPlaying",
  "auditionMode",
  "viewerMute",
  "soloTracks",
  "playUntilSec",
  "setPlayUntilSec",
  "clearSessionRegion",
  "setAudioError",
  "playbackRate",
);

function rawSourceSec(
  project: ProjectView,
  trackId: string,
  timelineSec: number,
  allowTimingHole = false,
): number | null {
  const clips = clipsForOriginTrack(project.clips.tracks, trackId);
  if (clips.length === 0) {
    return timelineSec;
  }
  return originalSourceSec(clips, timelineSec, allowTimingHole);
}

const SIBLING_GAP_FADE_SEC = 0.04;
const EOF_FADE_GAIN_STEP = 1 / 16;
const SIBLING_DRIFT_SEEK_SEC = 0.35;
// A raw element can report playing before its audio clock settles after a seek.
const SIBLING_SKIP_SETTLE_MS = 170;
const SIBLING_SKIP_RECOVERY_MS = 2_000;
const SIBLING_SKIP_RATE_ADJUSTMENT = 0.1;
const SIBLING_SKIP_ALIGNED_SEC = 0.012;

function originalSiblingGapGain(
  clips: ReturnType<typeof clipsForOriginTrack>,
  at: number,
): number {
  const covering = clips.filter(
    (clip) => clip.timeline_start <= at && at < clip.timeline_end,
  );
  const [clip] = covering;
  if (
    covering.length !== 1 ||
    clip?.source_id !== null ||
    !clip.timing?.steps.some((step) => step.delta_sec > 0)
  ) {
    return 1;
  }
  const pieces = clipVirtualPieces(clip);
  let gain = 1;
  for (let index = 1; index < pieces.length; index += 1) {
    const left = pieceTimelineEnd(pieces[index - 1]!);
    const right = pieces[index]!.tlA;
    if (right <= left) continue;
    const distance = Math.max(left - at, at - right, 0);
    gain = Math.min(gain, distance / SIBLING_GAP_FADE_SEC);
  }
  return gain;
}

function seekElement(el: HTMLAudioElement, mediaSec: number): void {
  el.currentTime = Math.min(Math.max(0, mediaSec), el.duration || mediaSec);
}

function seekPlayersToTimeline(
  players: Map<string, HTMLAudioElement>,
  project: ProjectView,
  timelineSec: number,
  auditionMode: string,
  threshold: number,
  allowTimingHole: boolean,
): void {
  if (auditionMode !== "raw") {
    for (const el of players.values()) {
      if (Math.abs(el.currentTime - timelineSec) > threshold) {
        seekElement(el, timelineSec);
      }
    }
    return;
  }
  for (const [key, el] of players) {
    if (key === "premix") {
      continue;
    }
    const sourceSec = rawSourceSec(project, key, timelineSec, allowTimingHole);
    if (sourceSec == null) {
      continue;
    }
    if (Math.abs(el.currentTime - sourceSec) > threshold) {
      seekElement(el, sourceSec);
    }
  }
}

type OriginalOffset = { clip: ClipRow | null; sourceMinusTimeline: number };

function originalOffsetAt(
  clips: ClipRow[],
  sourceSec: number,
  timelineSec: number,
  clock: "source" | "timeline",
): OriginalOffset | null {
  if (clips.length === 0) return { clip: null, sourceMinusTimeline: 0 };
  const [clip, competing] = clips.filter((row) =>
    clock === "source"
      ? coversSourceSec(row, sourceSec)
      : coversTimelineSec(row, timelineSec),
  );
  if (competing || clip?.source_id !== null) return null;
  return { clip, sourceMinusTimeline: sourceSec - timelineSec };
}

function originalOffsetChange(
  before: OriginalOffset | null | undefined,
  after: OriginalOffset | null,
): number | null {
  if (!before || !after || before.clip !== after.clip) return null;
  return after.sourceMinusTimeline - before.sourceMinusTimeline;
}

function masterClocks(
  master: HTMLAudioElement,
  masterKey: string,
  project: ProjectView | null,
  auditionMode: string,
): {
  transport: number;
  timeline: number;
  sourceSkip: boolean;
  originalOffset: OriginalOffset | null;
} {
  const sourceSec = master.currentTime;
  if (!project || auditionMode !== "raw" || masterKey === "premix") {
    return {
      transport: sourceSec,
      timeline: sourceSec,
      sourceSkip: false,
      originalOffset: null,
    };
  }
  const clips = clipsForOriginTrack(project.clips.tracks, masterKey);
  const mapped = sourcePointToTimeline(clips, sourceSec);
  if (mapped !== null) {
    return {
      transport: mapped,
      timeline: mapped,
      sourceSkip: false,
      originalOffset: originalOffsetAt(clips, sourceSec, mapped, "source"),
    };
  }
  const [clip, competing] = clips.filter((row) =>
    coversSourceSec(row, sourceSec),
  );
  // Original plays the recording through a skip. Hold the display at the
  // join without using that stationary time to drive other media.
  const join =
    !competing &&
    clip?.source_id === null &&
    clip.timing?.steps.some(
      ({ at, delta_sec }) => sourceSec >= at && sourceSec < at - delta_sec,
    )
      ? sourceSecInClipToTimeline(clip, sourceSec)
      : null;
  return {
    transport: sourceSec,
    timeline: join ?? sourceSec,
    sourceSkip: join !== null,
    originalOffset:
      clips.length === 0 ? { clip: null, sourceMinusTimeline: 0 } : null,
  };
}

function pickMaster(
  players: Map<string, HTMLAudioElement>,
): [string, HTMLAudioElement] | null {
  const premix = players.get("premix");
  if (premix) {
    return ["premix", premix];
  }
  const first = [...players.entries()][0];
  return first ?? null;
}

/** Fingerprint effect bypass state so stem players remount after A/B toggles. */
function effectsFingerprint(project: ProjectView): string {
  const parts: string[] = [];
  for (const track of project.tracks) {
    const fx = project.effects_by_track[track.id] ?? [];
    const bits = fx.map((e) => `${e.effect}:${e.bypass ? 1 : 0}`).join(",");
    const fresh =
      track.stem_is_fresh === true
        ? "1"
        : track.stem_is_fresh === false
          ? "0"
          : "x";
    parts.push(`${track.id}:${fresh}:${bits}`);
  }
  return parts.join("|");
}

/** What a track's stem renders from now; changes with edits, not the mix. */
function stemRenderHash(project: ProjectView, trackId: string): string {
  return project.render_status.tracks?.[trackId]?.render_hash ?? "";
}

function trackPlaybackUrl(
  project: ProjectView,
  projectPath: string,
  track: TrackView,
  kind: "stem" | "raw",
  renderIntent = track.stem_is_fresh === false,
): string {
  const trackId = track.id;
  if (kind === "raw") return audioUrl(projectPath, kind, trackId);
  const cacheKey = `${track.stem_is_fresh ? "f" : "s"}-${stemRenderHash(
    project,
    trackId,
  )}-${(project.effects_by_track[trackId] ?? [])
    .map((effect) => `${effect.effect}:${effect.bypass ? 1 : 0}`)
    .join(",")}`;
  return audioUrl(projectPath, kind, trackId, {
    rerender: renderIntent,
    cacheKey,
  });
}

/**
 * What the players load. They're rebuilt only when this changes: a saved
 * volume or mute change patches the project too, and rebuilding the players
 * would stop playback. The volume effect applies gains and mutes.
 */
function playerSourcesKey(
  project: ProjectView,
  source: "premix" | "stem" | "raw",
): string {
  if (source === "premix") {
    const premix = project.render_status.premix;
    return `premix:${premix.exists ? (premix.mtime_sec ?? 1) : 0}`;
  }
  return project.tracks
    .map((track) => {
      const content =
        source === "stem" ? stemRenderHash(project, track.id) : "";
      return `${track.id}:${trackHasAudioContent(track, project) ? 1 : 0}:${track.media_path ?? ""}:${content}`;
    })
    .join(",");
}

/**
 * Browser transport: HTMLAudioElement + HTTP Range.
 * - mix (no listen-only mute/solo, premix current): premix.wav
 * - mix with listen-only mute/solo or a premix stale vs the saved mix
 *   (volume, mute), or fx: processed stems at their output gain
 * - raw: source media files at their output gain (seek via clip timeline→source)
 */
export function useAudioTransport(enabled = true): void {
  const {
    project,
    projectPath,
    projectEpoch,
    playheadSec,
    playheadSeekRevision,
    setPlayheadSec,
    isPlaying: timelineIsPlaying,
    sourcePreview: preview,
    updateSourcePreview,
    setIsPlaying,
    auditionMode: chosenAuditionMode,
    viewerMute,
    soloTracks,
    playUntilSec,
    setPlayUntilSec,
    clearSessionRegion,
    setAudioError,
    playbackRate,
  } = useDaw(selectAudioTransportFields);

  // A frozen review plays only the published mix (#3605): the stems and sources are
  // the live edit, which the server refuses, so listen-only mute/solo and the raw and
  // stem auditions have nothing to play.
  const frozenReview = isFrozenReviewKey(projectPath);
  const auditionMode = frozenReview ? "mix" : chosenAuditionMode;
  // A following link serves whatever version is current at the same URL, so the version
  // keys both the URL and the element: a seek must never pull a newer mix into an older one.
  const reviewVersion = useReviewVersion();
  const token = shareTokenFromKey(projectPath);
  const frozenVersionId = frozenReview
    ? (reviewVersion?.versionId ??
      (token ? reviewVersionAtBootstrap(token) : null) ??
      "")
    : "";
  const isPlaying = preview ? preview.playing : timelineIsPlaying;
  const previewUrl = preview
    ? preview.media.kind === "rendered"
      ? preview.media.url
      : audioUrl(projectPath, "raw", preview.media.trackId, {
          ...(preview.media.sourceId !== null
            ? { sourceId: preview.media.sourceId }
            : {}),
          cacheKey: preview.media.cacheKey,
        })
    : null;
  const nominalVolume = useRef(new WeakMap<HTMLAudioElement, number>());
  const siblingGapGain = useRef(new Map<HTMLAudioElement, number>());
  const playersRef = useRef<Map<string, HTMLAudioElement>>(new Map());
  const rafRef = useRef<number | null>(null);
  const meterContextBarrier = useRef<HostMeterContextBarrier>({
    closing: null,
  });
  const meterMonitorRef = useRef<ReturnType<
    typeof createHostPlaybackMeterMonitor
  > | null>(null);
  const appliedSeekRevision = useRef(playheadSeekRevision);
  const drivingPlayheadRef = useRef(false);
  const playbackInputs = useStableCallback(() => ({
    preview,
    previewUrl,
    playheadSec,
    project,
    auditionMode,
    playUntilSec,
  }));

  // A premix mixed before a volume or mute change would play the old mix;
  // stems at their current output gain play the new one before a refresh.
  const premixStaleVsMix = project?.render_status.premix.stale_vs_mix === true;
  const needsMultitrack =
    !frozenReview &&
    (auditionMode !== "mix" ||
      premixStaleVsMix ||
      anySolo(soloTracks) ||
      Object.values(viewerMute).some(Boolean));

  const fxKey = project ? effectsFingerprint(project) : "";
  const playerSource =
    auditionMode === "raw"
      ? "raw"
      : !needsMultitrack && auditionMode === "mix"
        ? "premix"
        : "stem";
  const sourcesKey = project ? playerSourcesKey(project, playerSource) : "";
  const modeKey = previewUrl
    ? `source-preview:${previewUrl}`
    : `${auditionMode}:${needsMultitrack ? "mt" : "premix"}:${fxKey}:${sourcesKey}:${frozenVersionId}`;

  useEffect(() => {
    if (!enabled) {
      const players = playersRef.current;
      for (const el of players.values()) {
        el.pause();
        el.removeAttribute("src");
        el.load();
      }
      players.clear();
      if (rafRef.current != null) {
        cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
      return;
    }
    const {
      project,
      preview: startingPreview,
      previewUrl: startingPreviewUrl,
      playheadSec: startingPlayhead,
      playUntilSec: startingStop,
    } = playbackInputs();
    if (!project) {
      return;
    }
    const players = playersRef.current;
    for (const el of players.values()) {
      el.pause();
      el.removeAttribute("src");
      el.load();
    }
    players.clear();
    setAudioError(null);
    const playerEvents = new AbortController();

    const make = (key: string, url: string) => {
      const el = new Audio();
      el.preload = "metadata";
      el.src = url;
      el.addEventListener(
        "error",
        () => {
          if (useDawStore.getState().projectEpoch !== projectEpoch) {
            return;
          }
          const { preview: source, previewUrl: sourceUrl } = playbackInputs();
          if (key === "source-preview") {
            if (!source || sourceUrl !== url) return;
            updateSourcePreview(
              source.ownerId,
              source.generation,
              source.startSec,
              true,
              {
                kind: "unavailable",
                message: "The recording could not be loaded.",
              },
            );
          } else {
            if (source) return;
            setAudioError(`Failed to load audio (${key})`);
            setIsPlaying(false);
          }
        },
        { signal: playerEvents.signal },
      );
      players.set(key, el);
      applyElementRate(
        el,
        key === "source-preview" ? 1 : useDawStore.getState().playbackRate,
      );
    };

    if (startingPreviewUrl) {
      make("source-preview", startingPreviewUrl);
    } else if (!needsMultitrack && auditionMode === "mix") {
      if (!project.render_status.premix.exists) {
        // Tracks without source media have nothing to play. The absent premix
        // is expected until audio exists (#78).
        if (projectHasSourceAudio(project)) {
          setAudioError(NO_PREVIEW_ERROR);
        }
        return;
      }
      make(
        "premix",
        audioUrl(
          projectPath,
          "premix",
          undefined,
          frozenVersionId ? { cacheKey: frozenVersionId } : undefined,
        ),
      );
    } else {
      const kind: "stem" | "raw" = auditionMode === "raw" ? "raw" : "stem";
      for (const track of project.tracks) {
        if (!trackHasAudioContent(track, project)) {
          continue;
        }
        make(track.id, trackPlaybackUrl(project, projectPath, track, kind));
      }
    }

    const t = startingPreview?.startSec ?? startingPlayhead;
    for (const [key, el] of players) {
      const mediaSec =
        !startingPreview && auditionMode === "raw" && key !== "premix"
          ? (rawSourceSec(project, key, t, startingStop == null) ?? t)
          : t;
      const apply = () => {
        seekElement(el, mediaSec);
      };
      if (el.readyState >= 1) {
        apply();
      } else {
        el.addEventListener("loadedmetadata", apply, { once: true });
      }
    }

    return () => {
      playerEvents.abort();
      for (const el of players.values()) {
        el.pause();
        el.removeAttribute("src");
        el.load();
      }
      players.clear();
    };
  }, [
    enabled,
    projectPath,
    projectEpoch,
    modeKey,
    frozenVersionId,
    needsMultitrack,
    auditionMode,
    setAudioError,
    setIsPlaying,
    updateSourcePreview,
    playbackInputs,
  ]);

  useEffect(() => {
    if (!enabled || !project) {
      return;
    }
    const players = playersRef.current;
    const sourcePlayer = players.get("source-preview");
    if (sourcePlayer) {
      sourcePlayer.volume = 1;
      return;
    }
    const premix = players.get("premix");
    if (premix) {
      premix.volume = 1;
      return;
    }
    // Media elements can't boost (volume <= 1). Play each track at its output
    // gain (staging + volume); when one is boosted above 0 dB, lower every
    // track by that boost, so the balance still matches the mix.
    const playing = project.tracks.filter((track) => players.has(track.id));
    // The premix leaves saved-muted tracks out, so their boost doesn't count;
    // solo and listen-only mutes do, so toggling them keeps levels steady.
    const headroomDb = Math.max(
      0,
      ...playing.filter((track) => !track.muted).map(trackOutputGainDb),
    );
    for (const track of playing) {
      const el = players.get(track.id);
      if (!el) {
        continue;
      }
      const volume = trackIsAudible(
        track.id,
        track.muted,
        viewerMute,
        soloTracks,
      )
        ? Math.min(1, dbToLinear(trackOutputGainDb(track) - headroomDb))
        : 0;
      nominalVolume.current.set(el, volume);
      el.volume = volume * (siblingGapGain.current.get(el) ?? 1);
    }
  }, [project, viewerMute, soloTracks, auditionMode, modeKey, enabled]);

  useEffect(() => {
    if (!enabled) {
      return;
    }
    for (const el of playersRef.current.values()) {
      applyElementRate(el, preview ? 1 : playbackRate);
    }
  }, [playbackRate, enabled, modeKey, preview]);

  useEffect(() => {
    const explicitSeek = appliedSeekRevision.current !== playheadSeekRevision;
    if (
      !enabled ||
      playbackInputs().preview ||
      (drivingPlayheadRef.current && !explicitSeek) ||
      !project
    ) {
      return;
    }
    const threshold = explicitSeek ? 0 : isPlaying ? 0.5 : 0.12;
    seekPlayersToTimeline(
      playersRef.current,
      project,
      playheadSec,
      auditionMode,
      threshold,
      explicitSeek && isPlaying && playbackInputs().playUntilSec == null,
    );
    appliedSeekRevision.current = playheadSeekRevision;
  }, [
    playheadSec,
    playheadSeekRevision,
    isPlaying,
    project,
    auditionMode,
    enabled,
    playbackInputs,
  ]);

  useEffect(() => {
    if (!enabled) {
      return;
    }
    const players = [...playersRef.current.values()];
    if (players.length === 0) {
      if (isPlaying) {
        setIsPlaying(false);
      }
      return;
    }

    if (!isPlaying) {
      for (const el of players) {
        el.pause();
      }
      if (rafRef.current != null) {
        cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
      drivingPlayheadRef.current = false;
      return;
    }

    let cancelled = false;
    const gapGains = siblingGapGain.current;
    const inSiblingHole = new WeakSet<HTMLAudioElement>();
    const resumingSibling = new WeakMap<HTMLAudioElement, number>();
    const restartingSibling = new WeakMap<
      HTMLAudioElement,
      { playing: boolean }
    >();
    let lastLeadOffset: OriginalOffset | null = null;
    let lastSeekRevision = appliedSeekRevision.current;
    const lastSiblingOffsets = new WeakMap<HTMLAudioElement, OriginalOffset>();
    const recoveringSiblings = new Map<
      HTMLAudioElement,
      { startedMs: number; settleMs: number; rate: number; timeout: number }
    >();
    const finishSiblingRecovery = (el: HTMLAudioElement, rate: number) => {
      const recovery = recoveringSiblings.get(el);
      if (!recovery) return;
      recoveringSiblings.delete(el);
      window.clearTimeout(recovery.timeout);
      if (el.playbackRate !== rate || el.defaultPlaybackRate !== rate) {
        applyElementRate(el, rate);
      }
    };
    const setSiblingGain = (el: HTMLAudioElement, gain: number) => {
      const previous = gapGains.get(el) ?? 1;
      if (gain === previous) return;
      if (gain === 1) gapGains.delete(el);
      else gapGains.set(el, gain);
      el.volume = (nominalVolume.current.get(el) ?? 1) * gain;
    };
    const runEvents = new AbortController();
    const {
      preview: ownedPreview,
      playheadSec: startingPlayhead,
      playUntilSec: startingStop,
      project: proj,
      auditionMode: mode,
    } = playbackInputs();
    const startAt = ownedPreview?.startSec ?? startingPlayhead;

    const waitFor = (
      el: HTMLAudioElement,
      event: "loadedmetadata" | "seeked",
    ) =>
      new Promise<void>((resolve, reject) => {
        const ready = () => {
          el.removeEventListener("error", failed);
          resolve();
        };
        const failed = () => {
          el.removeEventListener(event, ready);
          reject(new Error("audio load failed"));
        };
        el.addEventListener(event, ready, {
          once: true,
          signal: runEvents.signal,
        });
        el.addEventListener("error", failed, {
          once: true,
          signal: runEvents.signal,
        });
      });

    const run = async () => {
      try {
        for (const [key, el] of playersRef.current) {
          if (el.readyState < 1) {
            await waitFor(el, "loadedmetadata");
          }
          let mediaSec = startAt;
          if (!ownedPreview && mode === "raw" && key !== "premix" && proj) {
            mediaSec =
              rawSourceSec(proj, key, startAt, startingStop == null) ?? startAt;
          }
          const target = Math.min(mediaSec, el.duration || mediaSec);
          if (Math.abs(el.currentTime - target) > 0.05) {
            const seeked = waitFor(el, "seeked");
            el.currentTime = target;
            await seeked;
          } else {
            el.currentTime = target;
          }
        }
        if (cancelled) {
          return;
        }
        if (!ownedPreview && mode === "raw" && proj && startingStop == null) {
          const master = pickMaster(playersRef.current)?.[0];
          for (const [key, el] of playersRef.current) {
            if (key === master) continue;
            const clips = clipsForOriginTrack(proj.clips.tracks, key);
            const gain = originalSiblingGapGain(clips, startAt);
            if (
              gain === 0 &&
              originalSourceSec(clips, startAt, false) == null
            ) {
              inSiblingHole.add(el);
            }
            setSiblingGain(el, gain);
          }
        }
        await Promise.all(
          [...playersRef.current.values()].map((el) => el.play()),
        );
      } catch (e) {
        if (!cancelled) {
          const msg = errorMessage(e);
          const blocked =
            e instanceof DOMException && e.name === "NotAllowedError";
          if (ownedPreview) {
            updateSourcePreview(
              ownedPreview.ownerId,
              ownedPreview.generation,
              startAt,
              true,
              blocked
                ? {
                    kind: "blocked",
                    message:
                      "Browser blocked playback. Select the audio control again to try.",
                  }
                : { kind: "unavailable", message: msg },
            );
            return;
          }
          setAudioError(
            blocked
              ? "Browser blocked autoplay. Click Play in the transport"
              : msg,
          );
          setIsPlaying(false);
        }
        return;
      }

      if (cancelled) return;

      const stopAudition = (at: number) => {
        for (const el of playersRef.current.values()) {
          el.pause();
        }
        setPlayheadSec(at);
        setIsPlaying(false);
        setPlayUntilSec(null);
        clearSessionRegion();
      };

      // A Stop or Pause can land before this effect's cleanup; never write a stale clock over it.
      const tick = () => {
        meterMonitorRef.current?.sync();
        const {
          preview: currentPreview,
          project: projNow,
          auditionMode: modeNow,
        } = playbackInputs();
        if (
          cancelled ||
          (ownedPreview
            ? currentPreview?.ownerId !== ownedPreview.ownerId ||
              currentPreview.generation !== ownedPreview.generation ||
              !currentPreview.playing
            : !useDawStore.getState().isPlaying)
        ) {
          return;
        }
        const picked = pickMaster(playersRef.current);
        if (!picked) {
          return;
        }
        const [masterKey, master] = picked;
        if (ownedPreview) {
          const stopped =
            master.ended ||
            master.currentTime >= ownedPreview.endSec - AUDITION_STOP_EPS_SEC;
          updateSourcePreview(
            ownedPreview.ownerId,
            ownedPreview.generation,
            Math.min(master.currentTime, ownedPreview.endSec),
            stopped,
          );
          if (stopped) {
            master.pause();
            return;
          }
          rafRef.current = requestAnimationFrame(tick);
          return;
        }
        if (master && !master.paused && !master.ended) {
          const {
            transport: t,
            timeline,
            sourceSkip,
            originalOffset: leadOffset,
          } = masterClocks(master, masterKey, projNow, modeNow);
          drivingPlayheadRef.current = true;
          setPlayheadSec(timeline, "playback");
          // Keep the flag through React's playhead effect (sync clear was a no-op).
          queueMicrotask(() => {
            drivingPlayheadRef.current = false;
          });
          const {
            playUntilSec: until,
            playbackRate: rate,
            playheadSeekRevision: seekRevision,
          } = useDawStore.getState();
          if (until != null && timeline >= until - AUDITION_STOP_EPS_SEC) {
            stopAudition(until);
            return;
          }
          if (sourceSkip || seekRevision !== lastSeekRevision) {
            for (const el of recoveringSiblings.keys()) {
              finishSiblingRecovery(el, rate);
            }
          }
          // Keep sibling raw players aligned to timeline as media clocks diverge at cuts.
          if (modeNow === "raw" && projNow && !sourceSkip) {
            const atPlaybackClock =
              seekRevision === appliedSeekRevision.current && !master.seeking;
            const leadChange =
              atPlaybackClock && seekRevision === lastSeekRevision
                ? originalOffsetChange(lastLeadOffset, leadOffset)
                : null;
            lastSeekRevision = seekRevision;
            lastLeadOffset = atPlaybackClock ? leadOffset : null;
            for (const [key, el] of playersRef.current) {
              if (key === masterKey) {
                continue;
              }
              const clips = clipsForOriginTrack(projNow.clips.tracks, key);
              const sourceSec = clips.length
                ? originalSourceSec(clips, t, false)
                : t;
              const gain = until == null ? originalSiblingGapGain(clips, t) : 1;
              const siblingOffset =
                sourceSec === null
                  ? null
                  : originalOffsetAt(clips, sourceSec, t, "timeline");
              const siblingChange = originalOffsetChange(
                lastSiblingOffsets.get(el),
                siblingOffset,
              );
              if (siblingOffset) lastSiblingOffsets.set(el, siblingOffset);
              else lastSiblingOffsets.delete(el);
              // A source skip raises that clip's source-minus-timeline offset.
              // Only a relative change needs a seek, even below normal drift tolerance.
              const relativeChange =
                leadChange !== null && siblingChange !== null
                  ? Math.abs(siblingChange - leadChange)
                  : 0;
              if (
                until != null ||
                leadChange === null ||
                siblingChange === null ||
                relativeChange > TIME_EPS_SEC
              ) {
                finishSiblingRecovery(el, rate);
              }
              const smallSkip =
                until == null &&
                leadChange !== null &&
                siblingChange !== null &&
                Math.max(leadChange, siblingChange) > TIME_EPS_SEC &&
                relativeChange > TIME_EPS_SEC &&
                relativeChange <= SIBLING_DRIFT_SEEK_SEC &&
                !el.seeking;
              if (sourceSec == null && gain === 0) {
                finishSiblingRecovery(el, rate);
                inSiblingHole.add(el);
                resumingSibling.delete(el);
                restartingSibling.delete(el);
              } else if (sourceSec != null && inSiblingHole.delete(el)) {
                setSiblingGain(el, 0);
                const reachedEnd = el.ended;
                seekElement(el, sourceSec);
                if (reachedEnd) {
                  const restart = { playing: false };
                  restartingSibling.set(el, restart);
                  void el.play().then(
                    () => {
                      if (!cancelled && restartingSibling.get(el) === restart) {
                        restart.playing = true;
                      }
                    },
                    (error: unknown) => {
                      if (!cancelled && restartingSibling.get(el) === restart) {
                        setAudioError(errorMessage(error));
                      }
                    },
                  );
                } else {
                  resumingSibling.set(el, Infinity);
                }
              } else if (sourceSec != null) {
                const siblingAhead = el.currentTime - sourceSec;
                const seekSiblingSkip =
                  smallSkip && Math.abs(siblingChange) > TIME_EPS_SEC;
                const keepSiblingContinuous =
                  smallSkip &&
                  !seekSiblingSkip &&
                  siblingAhead >= -SIBLING_SKIP_ALIGNED_SEC &&
                  siblingAhead <= SIBLING_DRIFT_SEEK_SEC &&
                  siblingAhead <=
                    rate *
                      SIBLING_SKIP_RATE_ADJUSTMENT *
                      (SIBLING_SKIP_RECOVERY_MS / 1000);
                if (seekSiblingSkip || keepSiblingContinuous) {
                  if (seekSiblingSkip) seekElement(el, sourceSec);
                  recoveringSiblings.set(el, {
                    startedMs: performance.now(),
                    settleMs: seekSiblingSkip ? SIBLING_SKIP_SETTLE_MS : 0,
                    rate,
                    timeout: window.setTimeout(
                      () =>
                        finishSiblingRecovery(
                          el,
                          useDawStore.getState().playbackRate,
                        ),
                      SIBLING_SKIP_RECOVERY_MS,
                    ),
                  });
                } else if (
                  !recoveringSiblings.has(el) &&
                  Math.abs(siblingAhead) > SIBLING_DRIFT_SEEK_SEC
                ) {
                  seekElement(el, sourceSec);
                }
              }
              const recovery = recoveringSiblings.get(el);
              if (recovery) {
                const ageMs = performance.now() - recovery.startedMs;
                if (
                  sourceSec == null ||
                  recovery.rate !== rate ||
                  ageMs >= SIBLING_SKIP_RECOVERY_MS
                ) {
                  finishSiblingRecovery(el, rate);
                } else if (
                  ageMs >= recovery.settleMs &&
                  !el.seeking &&
                  !el.paused &&
                  el.readyState >= 3
                ) {
                  const error = sourceSec - el.currentTime;
                  const adjustment = el.playbackRate - rate;
                  if (
                    Math.abs(error) <= SIBLING_SKIP_ALIGNED_SEC ||
                    adjustment * error < 0
                  ) {
                    finishSiblingRecovery(el, rate);
                  } else {
                    const adjustedRate = Math.min(
                      FOLLOW_RATE_MAX,
                      rate *
                        (1 + Math.sign(error) * SIBLING_SKIP_RATE_ADJUSTMENT),
                    );
                    if (el.playbackRate !== adjustedRate) {
                      applyElementRate(el, adjustedRate);
                    }
                  }
                }
              }
              const restart = restartingSibling.get(el);
              if (restart) {
                // A delayed output start can otherwise skip the quiet part of the fade.
                const restartGain =
                  restart.playing &&
                  !el.paused &&
                  !el.seeking &&
                  el.readyState >= 3
                    ? Math.min(
                        gain,
                        (gapGains.get(el) ?? 0) + EOF_FADE_GAIN_STEP,
                      )
                    : 0;
                setSiblingGain(el, restartGain);
                if (restartGain === 1) restartingSibling.delete(el);
                continue;
              }
              const now = performance.now() / 1000;
              let resumedAt = resumingSibling.get(el);
              if (resumedAt === Infinity && !el.seeking && !el.paused) {
                resumedAt = now;
                resumingSibling.set(el, now);
              }
              const resumeGain =
                resumedAt === undefined
                  ? 1
                  : Math.min(
                      1,
                      Math.max(0, (now - resumedAt) / SIBLING_GAP_FADE_SEC),
                    );
              if (resumeGain === 1) resumingSibling.delete(el);
              setSiblingGain(el, Math.min(gain, resumeGain));
            }
          }
          rafRef.current = requestAnimationFrame(tick);
          return;
        }
        if (master?.ended) {
          stopAudition(playbackInputs().playUntilSec ?? master.currentTime);
        }
      };
      rafRef.current = requestAnimationFrame(tick);
    };

    void run();

    return () => {
      cancelled = true;
      runEvents.abort();
      const rate = useDawStore.getState().playbackRate;
      for (const el of recoveringSiblings.keys()) {
        finishSiblingRecovery(el, rate);
      }
      for (const el of gapGains.keys()) setSiblingGain(el, 1);
      if (rafRef.current != null) {
        cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
    };
  }, [
    enabled,
    isPlaying,
    preview?.generation,
    modeKey,
    setIsPlaying,
    setPlayheadSec,
    setPlayUntilSec,
    clearSessionRegion,
    setAudioError,
    updateSourcePreview,
    playbackInputs,
  ]);
  useEffect(() => {
    if (!enabled) return;
    return bindPlaybackClock(() => {
      const {
        preview: currentPreview,
        project: projectNow,
        auditionMode: mode,
      } = playbackInputs();
      if (
        currentPreview ||
        useDawStore.getState().projectEpoch !== projectEpoch ||
        useDawStore.getState().playheadSeekRevision !==
          appliedSeekRevision.current
      )
        return null;
      const picked = pickMaster(playersRef.current);
      if (
        !picked ||
        !projectNow ||
        picked[1].paused ||
        picked[1].ended ||
        picked[1].readyState < 2 ||
        picked[1].seeking
      )
        return null;
      return masterClocks(picked[1], picked[0], projectNow, mode).timeline;
    });
  }, [enabled, projectEpoch, modeKey, playbackInputs]);
  useEffect(() => {
    const { project: currentProject, preview: currentPreview } =
      playbackInputs();
    if (
      !enabled ||
      !currentProject ||
      currentPreview ||
      isShareProjectKey(projectPath)
    )
      return;
    const monitor = createHostPlaybackMeterMonitor({
      contextBarrier: meterContextBarrier.current,
      clock: () => {
        const state = useDawStore.getState();
        const master = pickMaster(playersRef.current)?.[1];
        if (
          playbackInputs().preview ||
          state.projectEpoch !== projectEpoch ||
          !state.isPlaying ||
          !master ||
          master.paused ||
          master.ended ||
          master.seeking ||
          master.readyState < 3
        )
          return null;
        return { playbackRate: state.playbackRate };
      },
      tracks: () => {
        const state = useDawStore.getState();
        const { project: currentProject, auditionMode: mode } =
          playbackInputs();
        const master = pickMaster(playersRef.current);
        if (!currentProject || !master) return [];
        const { transport: timelineSec } = masterClocks(
          master[1],
          master[0],
          currentProject,
          mode,
        );
        return currentProject.tracks
          .filter((track) => trackHasAudioContent(track, currentProject))
          .map((track): HostMeterTrack => {
            const kind = mode === "raw" ? "raw" : "stem";
            const url = trackPlaybackUrl(
              currentProject,
              projectPath,
              track,
              kind,
            );
            const gain = trackIsAudible(
              track.id,
              track.muted,
              state.viewerMute,
              state.soloTracks,
            )
              ? dbToLinear(trackOutputGainDb(track))
              : 0;
            const mediaSec =
              mode === "raw"
                ? rawSourceSec(currentProject, track.id, timelineSec)
                : timelineSec;
            return mode === "raw"
              ? {
                  id: track.id,
                  url,
                  readUrl: url,
                  gain,
                  mediaSec,
                  delivery: "probe",
                }
              : {
                  id: track.id,
                  url,
                  readUrl: trackPlaybackUrl(
                    currentProject,
                    projectPath,
                    track,
                    kind,
                    false,
                  ),
                  gain,
                  mediaSec,
                  delivery: "wav",
                };
          });
      },
    });
    meterMonitorRef.current = monitor;
    const unbind = bindPlaybackMeterSource(monitor);
    return () => {
      unbind();
      monitor.dispose();
      if (meterMonitorRef.current === monitor) meterMonitorRef.current = null;
    };
  }, [enabled, projectPath, projectEpoch, modeKey, playbackInputs]);

  useEffect(() => {
    meterMonitorRef.current?.sync();
  }, [timelineIsPlaying, preview, project, playbackRate, playheadSeekRevision]);
}
