import { useEffect, useRef } from "react";
import { audioUrl, isFrozenReviewKey, reviewVersionAtBootstrap } from "../api";
import { applyElementRate } from "../audio/elementRate";
import { bindPlaybackClock } from "../audio/playbackClock";
import { shareTokenFromKey } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { pickDaw, useDaw } from "../state/useDaw";
import { errorMessage } from "../utils/apiError";
import { AUDITION_STOP_EPS_SEC } from "../utils/auditionStop";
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
  "playUntilSec",
  "setPlayUntilSec",
  "clearSessionRegion",
  "setAudioError",
  "playbackRate",
);

function seekElement(el: HTMLAudioElement, mediaSec: number): void {
  el.currentTime = Math.min(Math.max(0, mediaSec), el.duration || mediaSec);
}

function disposePlayer(el: HTMLAudioElement): void {
  el.pause();
  el.removeAttribute("src");
  el.load();
}

/**
 * Single-element HTMLAudio fallback used exclusively for owned `sourcePreview`
 * clips and published (`frozenReview`) copies whose manifest is refused. All live
 * timeline playback (`mix`, `fx`, `raw`) runs on `useProxyTransport`.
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
    playUntilSec,
    setPlayUntilSec,
    clearSessionRegion,
    setAudioError,
    playbackRate,
  } = useDaw(selectAudioTransportFields);

  const frozenReview = isFrozenReviewKey(projectPath);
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
  const playerRef = useRef<{
    key: "source-preview" | "premix";
    el: HTMLAudioElement;
  } | null>(null);
  const rafRef = useRef<number | null>(null);
  const appliedSeekRevision = useRef(playheadSeekRevision);
  const drivingPlayheadRef = useRef(false);

  const playbackInputs = useStableCallback(() => ({
    preview,
    previewUrl,
    playheadSec,
    project,
    playUntilSec,
  }));

  const modeKey = previewUrl
    ? `source-preview:${previewUrl}`
    : frozenReview
      ? `frozen:${frozenVersionId}`
      : "";

  useEffect(() => {
    if (!enabled || !modeKey) {
      if (playerRef.current) {
        disposePlayer(playerRef.current.el);
        playerRef.current = null;
      }
      if (rafRef.current != null) {
        cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
      return;
    }
    const {
      project: currentProject,
      preview: startingPreview,
      previewUrl: startingPreviewUrl,
      playheadSec: startingPlayhead,
    } = playbackInputs();
    if (!currentProject) {
      return;
    }
    if (playerRef.current) {
      disposePlayer(playerRef.current.el);
      playerRef.current = null;
    }
    setAudioError(null);
    const playerEvents = new AbortController();

    const key: "source-preview" | "premix" = startingPreviewUrl
      ? "source-preview"
      : "premix";
    const url =
      startingPreviewUrl ??
      audioUrl(
        projectPath,
        "premix",
        undefined,
        frozenVersionId ? { cacheKey: frozenVersionId } : undefined,
      );
    const el = new Audio();
    el.preload = "metadata";
    el.src = url;
    el.volume = 1;
    applyElementRate(
      el,
      key === "source-preview"
        ? 1
        : Math.max(0.25, useDawStore.getState().playbackRate),
    );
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
          setAudioError("Failed to load audio (premix)");
          setIsPlaying(false);
        }
      },
      { signal: playerEvents.signal },
    );
    playerRef.current = { key, el };

    const startAt = startingPreview?.startSec ?? startingPlayhead;
    const apply = () => seekElement(el, startAt);
    if (el.readyState >= 1) {
      apply();
    } else {
      el.addEventListener("loadedmetadata", apply, { once: true });
    }

    return () => {
      playerEvents.abort();
      if (playerRef.current?.el === el) {
        disposePlayer(el);
        playerRef.current = null;
      }
    };
  }, [
    enabled,
    projectPath,
    projectEpoch,
    modeKey,
    frozenVersionId,
    setAudioError,
    setIsPlaying,
    updateSourcePreview,
    playbackInputs,
  ]);

  useEffect(() => {
    if (!enabled || !playerRef.current) {
      return;
    }
    const { key, el } = playerRef.current;
    applyElementRate(
      el,
      key === "source-preview" || preview ? 1 : Math.max(0.25, playbackRate),
    );
  }, [playbackRate, enabled, modeKey, preview]);

  useEffect(() => {
    const explicitSeek = appliedSeekRevision.current !== playheadSeekRevision;
    if (
      !enabled ||
      playbackInputs().preview ||
      (drivingPlayheadRef.current && !explicitSeek) ||
      !project ||
      !playerRef.current ||
      playerRef.current.key !== "premix"
    ) {
      return;
    }
    const threshold = explicitSeek ? 0 : isPlaying ? 0.5 : 0.12;
    const { el } = playerRef.current;
    if (Math.abs(el.currentTime - playheadSec) > threshold) {
      seekElement(el, playheadSec);
    }
    appliedSeekRevision.current = playheadSeekRevision;
  }, [
    playheadSec,
    playheadSeekRevision,
    isPlaying,
    project,
    enabled,
    playbackInputs,
  ]);

  useEffect(() => {
    if (!enabled) {
      return;
    }
    const current = playerRef.current;
    if (!current) {
      if (isPlaying) {
        setIsPlaying(false);
      }
      return;
    }
    const { el } = current;

    if (!isPlaying) {
      el.pause();
      if (rafRef.current != null) {
        cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
      drivingPlayheadRef.current = false;
      return;
    }

    let cancelled = false;
    const runEvents = new AbortController();
    const { preview: ownedPreview, playheadSec: startingPlayhead } =
      playbackInputs();
    const startAt = ownedPreview?.startSec ?? startingPlayhead;
    const waitFor = (event: string) =>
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
        if (el.readyState < 1) {
          await waitFor("loadedmetadata");
        }
        const target = Math.min(Math.max(0, startAt), el.duration || startAt);
        if (Math.abs(el.currentTime - target) > 0.05) {
          const seeked = waitFor("seeked");
          el.currentTime = target;
          await seeked;
        } else {
          el.currentTime = target;
        }
        if (cancelled) {
          return;
        }
        await el.play();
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
        el.pause();
        setPlayheadSec(at);
        setIsPlaying(false);
        setPlayUntilSec(null);
        clearSessionRegion();
      };

      const tick = () => {
        const { preview: currentPreview } = playbackInputs();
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
        if (ownedPreview) {
          const stopped =
            el.ended ||
            el.currentTime >= ownedPreview.endSec - AUDITION_STOP_EPS_SEC;
          updateSourcePreview(
            ownedPreview.ownerId,
            ownedPreview.generation,
            Math.min(el.currentTime, ownedPreview.endSec),
            stopped,
          );
          if (stopped) {
            el.pause();
            return;
          }
          rafRef.current = requestAnimationFrame(tick);
          return;
        }
        if (!el.paused && !el.ended) {
          const timeline = el.currentTime;
          drivingPlayheadRef.current = true;
          setPlayheadSec(timeline, "playback");
          queueMicrotask(() => {
            drivingPlayheadRef.current = false;
          });
          const until = useDawStore.getState().playUntilSec;
          if (until != null && timeline >= until - AUDITION_STOP_EPS_SEC) {
            stopAudition(until);
            return;
          }
          rafRef.current = requestAnimationFrame(tick);
          return;
        }
        if (el.ended) {
          stopAudition(playbackInputs().playUntilSec ?? el.currentTime);
        }
      };
      rafRef.current = requestAnimationFrame(tick);
    };

    void run();

    return () => {
      cancelled = true;
      runEvents.abort();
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
      const { preview: currentPreview } = playbackInputs();
      const current = playerRef.current;
      if (
        !current ||
        current.key !== "premix" ||
        currentPreview ||
        useDawStore.getState().projectEpoch !== projectEpoch ||
        useDawStore.getState().playheadSeekRevision !==
          appliedSeekRevision.current
      ) {
        return null;
      }
      const { el } = current;
      if (el.paused || el.ended || el.readyState < 2 || el.seeking) {
        return null;
      }
      return el.currentTime;
    });
  }, [enabled, projectEpoch, modeKey, playbackInputs]);
}
