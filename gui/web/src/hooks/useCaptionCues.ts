import { useEffect, useRef, useState } from "react";
import {
  type CaptionCueResponse,
  fetchCaptionCues,
  type TriedCaptions,
} from "../api";
import { useDawStore } from "../state/dawStore";
import type { AspectRatio } from "../video/compositorLayout";

/** Edits closer together than this, like a run of cuts, ask once. */
export const CUES_SETTLE_MS = 300;
/** A host that can't answer is asked once more after this. */
const RETRY_MS = 2000;

type LoadedCues = {
  /** What the cues were read for. */
  readonly key: string;
  readonly tried: TriedCaptions | null;
  /** Null when the host could not answer. */
  readonly cues: readonly CaptionCueResponse[] | null;
};

/**
 * When the show has which captions, null until they are read. Read again after every edit;
 * until then the old ones stay. `tried` shows other settings than the saved ones, and the
 * answer names the ones it was read with.
 */
export function useCaptionCues(
  projectPath: string,
  aspect: AspectRatio,
  tried: TriedCaptions | null = null,
): Omit<LoadedCues, "key"> | null {
  const transcript = useDawStore((s) => s.project?.transcript);
  const video = useDawStore((s) => s.project?.video);
  // Moves with every edit, also of the name titles that captions make room for.
  const editHead = useDawStore(
    (s) => s.project?.history?.edit_head_id ?? s.project?.history?.head_id,
  );
  const [loaded, setLoaded] = useState<LoadedCues | null>(null);
  const key = `${aspect}\n${projectPath}`;
  const loadedRef = useRef<LoadedCues | null>(null);

  useEffect(() => {
    const keep = (cues: LoadedCues["cues"]) => {
      loadedRef.current = { key, tried, cues };
      setLoaded(loadedRef.current);
    };
    const controller = new AbortController();
    const { signal } = controller;
    let timer: number | undefined;
    const read = async (triesLeft: number) => {
      try {
        const cues = await fetchCaptionCues(projectPath, aspect, tried, signal);
        if (signal.aborted) return;
        keep(cues);
      } catch {
        if (signal.aborted) return;
        // No captions rather than the ones from before the edit, at the wrong times.
        keep(null);
        if (triesLeft > 0) {
          timer = window.setTimeout(() => void read(triesLeft - 1), RETRY_MS);
        }
      }
    };
    const last = loadedRef.current;
    const onlyEdited = last?.key === key && last.tried === tried;
    timer = window.setTimeout(
      () => void read(1),
      onlyEdited ? CUES_SETTLE_MS : 0,
    );
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [aspect, editHead, key, projectPath, transcript, tried, video]);

  return loaded?.key === key ? loaded : null;
}
