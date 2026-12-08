import type { StateCreator } from "zustand";
import { guestHearsMixOnly } from "../shareMode";
import type {
  AuditionMode,
  EditedAudition,
  SessionRegion,
} from "../types/session";
import {
  formatPlaybackSpeed,
  isPlaybackSpeed,
  nextPlaybackSpeed,
  readPlaybackSpeedPref,
  writePlaybackSpeedPref,
} from "../utils/playbackSpeedPref";
import { clampToSession } from "../utils/time";
import { afterStop, afterTransport } from "./composerSession";
import { effectiveChosen, playbackSpeedRefusal } from "./playbackSpeed";
import { playheadRevealPatch } from "./selectionSlice";
import type { DawStore } from "./types";

type TransportSlice = Pick<
  DawStore,
  | "sourcePreviewGeneration"
  | "sourcePreview"
  | "sourcePreviewPositionSec"
  | "sourcePreviewError"
  | "beginSourcePreview"
  | "updateSourcePreview"
  | "releaseSourcePreview"
  | "playheadSec"
  | "playheadSeekRevision"
  | "isPlaying"
  | "playStartSec"
  | "auditionMode"
  | "editedAudition"
  | "viewerMute"
  | "soloTracks"
  | "soloPreview"
  | "sessionRegion"
  | "lastAgentQuery"
  | "playUntilSec"
  | "audioError"
  | "chosenPlaybackRate"
  | "setPlaybackSpeed"
  | "adoptPlaybackSpeed"
  | "cyclePlaybackSpeed"
  | "setPlayheadSec"
  | "setIsPlaying"
  | "togglePlaying"
  | "stopPlayback"
  | "setAuditionMode"
  | "setViewerMuteMap"
  | "setSoloMap"
  | "setSoloPreview"
  | "toggleViewerMute"
  | "toggleSolo"
  | "setPlayUntilSec"
  | "beginAudition"
  | "setAudioError"
  | "clearSessionRegion"
>;

/**
 * How `playStartSec` changes when the transport becomes `playing` at `atSec`.
 * A not-playing → playing edge records the start (Stop returns there). A
 * playhead move while already stopped or paused (a seek, a seek link,
 * following someone, an agent seek) is a new start, so Stop no longer rewinds
 * past it. Pause, and a write of the same playhead while paused, keep it.
 */
export function playStartPatch(
  s: Pick<DawStore, "isPlaying" | "playheadSec">,
  playing: boolean,
  atSec: number,
): Partial<Pick<DawStore, "playStartSec">> {
  if (playing) {
    return s.isPlaying ? {} : { playStartSec: atSec };
  }
  return !s.isPlaying && atSec !== s.playheadSec ? { playStartSec: null } : {};
}

/** Pause, Stop, Play and end of media put a scan back to the chosen speed; a followed leader's rate is theirs. */
export function unshuttledRate(
  s: Pick<DawStore, "followingClientId" | "chosenPlaybackRate" | "projectPath">,
): Partial<Pick<DawStore, "playbackRate">> {
  return s.followingClientId == null
    ? { playbackRate: effectiveChosen(s) }
    : {};
}

export function episodeTransportBlocked(s: Pick<DawStore, "stage">): boolean {
  return s.stage === "record";
}

/** Where Stop leaves the playhead: the play start, clamped to the current timeline. */
export function stopTargetSec(
  s: Pick<DawStore, "playStartSec" | "playheadSec" | "project">,
): number {
  if (s.playStartSec == null) {
    return s.playheadSec;
  }
  return clampToSession(
    s.playStartSec,
    s.project?.timeline_duration_sec ?? Number.NaN,
  );
}

/** Transport state tied to one project; `hydrate` clears it when the project path changes. */
export function transportProjectInitial() {
  return {
    sourcePreview: null,
    sourcePreviewPositionSec: null,
    sourcePreviewError: null,
    playheadSec: 0,
    isPlaying: false,
    playStartSec: null as number | null,
    viewerMute: {},
    soloTracks: {},
    soloPreview: false,
    sessionRegion: null as SessionRegion | null,
    lastAgentQuery: null as string | null,
    playUntilSec: null as number | null,
    audioError: null as string | null,
  };
}

export const createTransportSlice: StateCreator<
  DawStore,
  [],
  [],
  TransportSlice
> = (set, get) => ({
  ...transportProjectInitial(),
  chosenPlaybackRate: readPlaybackSpeedPref(),
  setPlaybackSpeed: (rate) => {
    if (!isPlaybackSpeed(rate)) {
      return;
    }
    const s = get();
    const blocked = playbackSpeedRefusal(s);
    if (blocked !== undefined) {
      s.announceStatus(blocked, { toast: false });
      return;
    }
    writePlaybackSpeedPref(rate);
    set({ chosenPlaybackRate: rate, playbackRate: rate });
    s.announceStatus(`Playback speed ${formatPlaybackSpeed(rate)}`, {
      toast: false,
    });
  },
  adoptPlaybackSpeed: (rate) => {
    const s = get();
    if (s.chosenPlaybackRate === rate) {
      return;
    }
    // Playing at the chosen speed follows the new one; a scan or a followed leader keeps its rate.
    const atChosen =
      s.followingClientId == null && s.playbackRate === effectiveChosen(s);
    set({
      chosenPlaybackRate: rate,
      ...(atChosen
        ? {
            playbackRate: effectiveChosen({
              chosenPlaybackRate: rate,
              projectPath: s.projectPath,
            }),
          }
        : {}),
    });
  },
  cyclePlaybackSpeed: () =>
    get().setPlaybackSpeed(nextPlaybackSpeed(get().chosenPlaybackRate)),
  sourcePreviewGeneration: 0,
  beginSourcePreview: (request) => {
    if (episodeTransportBlocked(get())) return;
    // Starting a source-preview Hear is strong local navigation: it ends follow.
    get().stopFollow("local");
    set((s) => ({
      sourcePreview: {
        ...request,
        projectEpoch: s.projectEpoch,
        generation: s.sourcePreviewGeneration + 1,
        playing: true,
      },
      sourcePreviewGeneration: s.sourcePreviewGeneration + 1,
      sourcePreviewPositionSec: request.startSec,
      sourcePreviewError: null,
      ...afterTransport(s, true),
    }));
  },
  updateSourcePreview: (
    ownerId,
    generation,
    positionSec,
    stopped = false,
    error,
  ) =>
    set((s) => {
      if (
        s.sourcePreview?.ownerId !== ownerId ||
        s.sourcePreview.generation !== generation
      )
        return {};
      return {
        sourcePreviewPositionSec: positionSec,
        ...(stopped
          ? { sourcePreview: { ...s.sourcePreview, playing: false } }
          : {}),
        ...(error ? { sourcePreviewError: error } : {}),
      };
    }),
  releaseSourcePreview: (ownerId) =>
    set((s) =>
      s.sourcePreview?.ownerId === ownerId
        ? {
            sourcePreview: null,
            sourcePreviewGeneration: s.sourcePreviewGeneration + 1,
            sourcePreviewPositionSec: null,
            sourcePreviewError: null,
          }
        : {},
    ),
  playheadSeekRevision: 0,
  auditionMode: "mix" as AuditionMode,
  editedAudition: "mix" as EditedAudition,
  setPlayheadSec: (playheadSec, origin = "seek", reveal = null) =>
    set((s) => ({
      ...(origin === "seek" ? playheadRevealPatch(s, reveal, playheadSec) : {}),
      sourcePreview: null,
      sourcePreviewGeneration: s.sourcePreviewGeneration + 1,
      playheadSec,
      playheadSeekRevision:
        s.playheadSeekRevision + (origin === "seek" ? 1 : 0),
      ...playStartPatch(s, s.isPlaying, playheadSec),
    })),
  setIsPlaying: (isPlaying) =>
    set((s) =>
      isPlaying && episodeTransportBlocked(s)
        ? {}
        : {
            sourcePreview: null,
            sourcePreviewGeneration: s.sourcePreviewGeneration + 1,
            isPlaying,
            ...(isPlaying === s.isPlaying ? {} : afterTransport(s, isPlaying)),
            ...(isPlaying ? {} : unshuttledRate(s)),
            ...playStartPatch(s, isPlaying, s.playheadSec),
            // Local transport owns the clock — clear agent audition auto-stop.
            playUntilSec: isPlaying ? null : s.playUntilSec,
          },
    ),
  togglePlaying: () =>
    set((s) => {
      const next = !s.isPlaying;
      if (next && episodeTransportBlocked(s)) return {};
      return {
        sourcePreview: null,
        sourcePreviewGeneration: s.sourcePreviewGeneration + 1,
        isPlaying: next,
        ...afterTransport(s, next),
        ...unshuttledRate(s),
        ...playStartPatch(s, next, s.playheadSec),
        playUntilSec: next ? null : s.playUntilSec,
      };
    }),
  stopPlayback: () =>
    set((s) => ({
      sourcePreview: null,
      sourcePreviewGeneration: s.sourcePreviewGeneration + 1,
      isPlaying: false,
      ...afterStop(s),
      ...unshuttledRate(s),
      playheadSec: stopTargetSec(s),
      playheadSeekRevision: s.playheadSeekRevision + 1,
      playStartSec: null,
    })),
  setAuditionMode: (auditionMode) =>
    set((s) => {
      const mode = guestHearsMixOnly(s.guestMode) ? "mix" : auditionMode;
      return {
        sourcePreview: null,
        sourcePreviewGeneration: s.sourcePreviewGeneration + 1,
        auditionMode: mode,
        ...(mode === "raw" ? {} : { editedAudition: mode }),
      };
    }),
  setViewerMuteMap: (viewerMute) => set({ viewerMute }),
  setSoloMap: (soloTracks) => set({ soloTracks }),
  setSoloPreview: (soloPreview) => set({ soloPreview }),
  toggleViewerMute: (trackId) =>
    set((s) => ({
      viewerMute: { ...s.viewerMute, [trackId]: !s.viewerMute[trackId] },
    })),
  toggleSolo: (trackId) =>
    set((s) => ({
      soloTracks: { ...s.soloTracks, [trackId]: !s.soloTracks[trackId] },
    })),
  setPlayUntilSec: (playUntilSec) => set({ playUntilSec }),
  beginAudition: ({ playheadSec, untilSec }) =>
    set((s) =>
      episodeTransportBlocked(s)
        ? {}
        : {
            sourcePreview: null,
            sourcePreviewGeneration: s.sourcePreviewGeneration + 1,
            playheadSec,
            playheadSeekRevision: s.playheadSeekRevision + 1,
            isPlaying: true,
            ...(s.isPlaying ? {} : afterTransport(s, true)),
            ...unshuttledRate(s),
            playStartSec: playheadSec,
            playUntilSec: untilSec,
          },
    ),
  setAudioError: (audioError) => set({ audioError }),
  clearSessionRegion: () =>
    set({
      sessionRegion: null,
      playUntilSec: null,
      lastAgentQuery: null,
    }),
});
