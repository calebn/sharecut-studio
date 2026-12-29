import { useCallback, useEffect, useRef, useState } from "react";
import {
  clearOtherPreviews,
  fetchOtherPreviews,
  type VideoOtherPreviewsClearResponse,
  type VideoOtherPreviewsResponse,
} from "../api";
import { useProjectMutation } from "../hooks/useProjectMutation";
import { isAbortError } from "../utils/apiError";
import { plural } from "../utils/format";
import { formatStorageBytes } from "../video/videoStorageModel";

type Counted = {
  projectPath: string;
  /** Null when they couldn't be counted. */
  previews: VideoOtherPreviewsResponse | null;
};

export type OtherPreviewsModel = {
  previews: VideoOtherPreviewsResponse | null;
  /** They were read, or that failed; until then the host still counts. */
  counted: boolean;
  clearing: boolean;
  /** What the last clearing did, if there was one. */
  cleared: VideoOtherPreviewsClearResponse | null;
  error: string | null;
  clear: () => Promise<void>;
  /** Read the folders again instead of using a count of the last minutes. */
  countAgain: () => void;
};

/** The size row's text: "14.2 GB in 6 episodes". */
export function otherPreviewsSize({
  previews,
  counted,
}: Pick<OtherPreviewsModel, "previews" | "counted">): string {
  if (!counted) return "Counting…";
  if (previews === null) return "Couldn't count them";
  if (previews.episodes === 0) {
    return previews.episodes_not_counted > 0 ? "Couldn't count them" : "None";
  }
  return `${formatStorageBytes(previews.bytes)} in ${previews.episodes} ${plural(previews.episodes, "episode")}`;
}

/**
 * What the previews of every other episode take. The host reads many folders for it, so it is
 * asked on its own, and nothing waits for the answer. *onCleared* reads the rest of the section
 * again, since the disk has more room by then.
 */
export function useOtherPreviews(
  enabled: boolean,
  projectPath: string,
  onCleared: () => Promise<void>,
): OtherPreviewsModel {
  const [counted, setCounted] = useState<Counted | null>(null);
  const [cleared, setCleared] = useState<{
    projectPath: string;
    result: VideoOtherPreviewsClearResponse;
  } | null>(null);
  const readRef = useRef<AbortController | null>(null);
  const {
    busy: clearing,
    error,
    run,
  } = useProjectMutation(`other-previews:${projectPath}`);

  const count = useCallback(
    (again: boolean) => {
      readRef.current?.abort();
      const read = new AbortController();
      readRef.current = read;
      const answer = (previews: VideoOtherPreviewsResponse | null) => {
        if (!read.signal.aborted) setCounted({ projectPath, previews });
      };
      fetchOtherPreviews(projectPath, read.signal, again).then(
        answer,
        (failure: unknown) => {
          if (!isAbortError(failure)) answer(null);
        },
      );
    },
    [projectPath],
  );
  const countAgain = useCallback(() => count(true), [count]);

  useEffect(() => {
    if (!enabled) return;
    count(false);
    return () => readRef.current?.abort();
  }, [enabled, count]);

  const clear = useCallback(async () => {
    setCleared(null);
    const result = await run(() => clearOtherPreviews(projectPath));
    if (result === undefined) return;
    setCleared({ projectPath, result });
    count(false);
    void onCleared();
  }, [count, onCleared, projectPath, run]);

  const scoped = counted?.projectPath === projectPath ? counted : null;
  return {
    previews: scoped?.previews ?? null,
    counted: scoped !== null,
    clearing,
    cleared: cleared?.projectPath === projectPath ? cleared.result : null,
    error,
    clear,
    countAgain,
  };
}
