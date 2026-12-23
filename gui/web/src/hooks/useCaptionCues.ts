import { useEffect, useRef, useState } from "react";
import { type CaptionCueResponse, fetchCaptionCues } from "../api";
import { useDawStore } from "../state/dawStore";
import type { AspectRatio } from "../video/compositorLayout";

/** Edits closer together than this, like a run of cuts, ask once. */
export const CUES_SETTLE_MS = 300;
/** A host that can't answer is asked once more after this. */
const RETRY_MS = 2000;

const NO_CUES: readonly CaptionCueResponse[] = [];

type LoadedCues = {
  readonly key: string;
  readonly cues: readonly CaptionCueResponse[];
};

/**
 * When the show has which captions. Read again after every edit; until then
 * the old ones stay.
 */
export function useCaptionCues(
  projectPath: string,
  aspect: AspectRatio,
): readonly CaptionCueResponse[] {
  const transcript = useDawStore((s) => s.project?.transcript);
  const video = useDawStore((s) => s.project?.video);
  // Moves with every edit, also of the name titles that captions make room for.
  const editHead = useDawStore(
    (s) => s.project?.history?.edit_head_id ?? s.project?.history?.head_id,
  );
  const [loaded, setLoaded] = useState<LoadedCues | null>(null);
  const key = `${aspect}\n${projectPath}`;
  const loadedKeyRef = useRef<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    let timer: number | undefined;
    const read = async (triesLeft: number) => {
      try {
        const cues = await fetchCaptionCues(projectPath, aspect, signal);
        if (signal.aborted) return;
        loadedKeyRef.current = key;
        setLoaded({ key, cues });
      } catch {
        if (signal.aborted) return;
        // No captions rather than the ones from before the edit, at the wrong times.
        setLoaded(null);
        if (triesLeft > 0) {
          timer = window.setTimeout(() => void read(triesLeft - 1), RETRY_MS);
        }
      }
    };
    timer = window.setTimeout(
      () => void read(1),
      loadedKeyRef.current === key ? CUES_SETTLE_MS : 0,
    );
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [aspect, editHead, key, projectPath, transcript, video]);

  return loaded?.key === key ? loaded.cues : NO_CUES;
}
