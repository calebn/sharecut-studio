import { memo } from "react";
import type { PlayerChapter } from "./Player";

/** A key for each row that stays with its chapter; two chapters may share a title. */
function rowKeys(chapters: readonly PlayerChapter[]): string[] {
  const seen = new Map<string, number>();
  return chapters.map(({ title }) => {
    const nth = seen.get(title) ?? 0;
    seen.set(title, nth + 1);
    return `${title}:${nth}`;
  });
}

/** The chapter list: one row per chapter, the current one marked. Shared by the expanded Player and the Chapters sheet. */
export const PlayerChapters = memo(function PlayerChapters({
  chapters,
  current,
  onChapter,
}: {
  chapters: readonly PlayerChapter[];
  current?: number;
  onChapter?: (index: number) => void;
}) {
  if (chapters.length === 0) return null;
  const keys = rowKeys(chapters);
  return (
    <ol className="sys-player-chapters" aria-label="Chapters">
      {chapters.map((entry, index) => (
        <li key={keys[index]}>
          <button
            type="button"
            className="sys-row-btn"
            aria-current={index === current ? "true" : undefined}
            onClick={() => onChapter?.(index)}
          >
            <span className="sys-row-title">{entry.title}</span>
            <span className="sys-mono">{entry.time}</span>
          </button>
        </li>
      ))}
    </ol>
  );
});
