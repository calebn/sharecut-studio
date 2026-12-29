import { useCallback, useMemo, useState } from "react";
import type { TrackView } from "../../types/project";
import { readLocal, writeLocal } from "../../utils/storage";

type Kept = Pick<TrackView, "id" | "media_path">;

const keptKey = (projectPath: string) =>
  `sharecut.prepare.keptWords:${projectPath}`;
const mark = (track: Kept) => JSON.stringify([track.id, track.media_path]);

function readMarks(projectPath: string): string[] {
  try {
    const marks: unknown = JSON.parse(readLocal(keptKey(projectPath)) ?? "[]");
    return Array.isArray(marks) ? marks : [];
  } catch {
    return [];
  }
}

/**
 * Remembers the tracks whose hand-fixed words the person kept after their audio was replaced,
 * so Prepare doesn't call that audio new again. Another replacement asks again.
 */
export function useKeptWords(projectPath: string) {
  const [added, setAdded] = useState<{ path: string; marks: string[] }>({
    path: projectPath,
    marks: [],
  });
  const marks = useMemo(
    () =>
      new Set([
        ...readMarks(projectPath),
        ...(added.path === projectPath ? added.marks : []),
      ]),
    [projectPath, added],
  );
  const isKept = useCallback((track: Kept) => marks.has(mark(track)), [marks]);
  const keepWords = useCallback(
    (tracks: readonly Kept[]) => {
      const next = [...new Set([...marks, ...tracks.map(mark)])];
      writeLocal(keptKey(projectPath), JSON.stringify(next));
      setAdded({ path: projectPath, marks: next });
    },
    [marks, projectPath],
  );
  return { isKept, keepWords };
}
