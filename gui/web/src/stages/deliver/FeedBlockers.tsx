import { SystemIcon } from "../../system/SystemIcon";
import type { Fix } from "../../types/feedView";
import { Button } from "../../ui";
import { type FeedBlocker, fixLabel } from "./feedLogic";

type Props = {
  blockers: readonly FeedBlocker[];
  onFix: (fix: Fix) => void;
  blockOf: (fix: Fix) => string | null;
  readOnly: boolean;
  onFocusNeed?: (el: HTMLElement) => void;
};

export const WRITE_FOCUS_KEY = "feed:write";

const keyOf = (blocker: FeedBlocker) => `feed:need:${blocker.id}`;

function thenOf(blockers: readonly FeedBlocker[], at: number): string {
  const later = blockers.slice(at + 1).map(keyOf);
  const earlier = blockers.slice(0, at).map(keyOf).reverse();
  return [...later, WRITE_FOCUS_KEY, ...earlier].join(" ");
}

export function FeedBlockers({
  blockers,
  onFix,
  blockOf,
  readOnly,
  onFocusNeed,
}: Props) {
  if (blockers.length === 0) return null;
  return (
    <ul
      className="fd-needs"
      aria-label="Needed for the feed file"
      data-focus-list="feed:needs"
    >
      {blockers.map((blocker, at) => {
        const fix = readOnly ? null : blocker.fix;
        const blocked = fix ? blockOf(fix) : null;
        const hint = blocked ? blocked.replace(/\.$/, "") : blocker.hint;
        return (
          <li key={blocker.id} className="fd-need">
            <SystemIcon name="octagon-alert" size={16} />
            <span className="fd-need-label">{blocker.label}</span>
            {hint ? <span className="fd-need-hint">{hint}</span> : null}
            {fix && !blocked ? (
              <Button
                aria-label={`${fixLabel(fix)}: ${blocker.label}`}
                data-focus-key={keyOf(blocker)}
                data-focus-then={thenOf(blockers, at)}
                onFocus={(event) => onFocusNeed?.(event.currentTarget)}
                onClick={() => onFix(fix)}
              >
                {fixLabel(fix)}
              </Button>
            ) : null}
          </li>
        );
      })}
    </ul>
  );
}
