import { type KeyboardEvent, useEffect, useId, useRef, useState } from "react";
import type { TunnelStatus } from "../../types/tunnel";
import { useOutsidePointerDown } from "../../ui/useOutsidePointerDown";
import {
  ONLINE_SHARING_GUIDE_URL,
  retryAtClock,
  retryCountdown,
  tunnelStatusCopy,
} from "./tunnelStatusCopy";

function prefersReducedMotion(): boolean {
  return (
    window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false
  );
}

/** A ticking countdown to `retryAt`, or the static clock time under reduced motion. */
function useRetryText(retryAt: number | null): string | null {
  const reduce = prefersReducedMotion();
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (retryAt === null || reduce) {
      return;
    }
    const update = () => setNow(Date.now());
    const first = setTimeout(update, 0);
    const timer = setInterval(update, 1000);
    return () => {
      clearTimeout(first);
      clearInterval(timer);
    };
  }, [retryAt, reduce]);
  if (retryAt === null) {
    return null;
  }
  return reduce ? retryAtClock(retryAt) : retryCountdown(retryAt, now);
}

/** Invite sheet line: can guests open this host's links right now, and what to do if not. */
export function TunnelStatusLine({ status }: { status: TunnelStatus }) {
  const copy = tunnelStatusCopy(status);
  const retry = useRetryText(
    status.state === "reconnecting" ? (status.retry_at ?? null) : null,
  );
  const [fixOpen, setFixOpen] = useState(false);
  const fixId = useId();
  const fixButton = useRef<HTMLButtonElement>(null);
  const fixPanel = useRef<HTMLDivElement>(null);
  const fixSummary = copy?.fix?.summary ?? null;
  useEffect(() => {
    setFixOpen(false);
  }, [status.state, fixSummary]);
  useOutsidePointerDown({
    liveRefs: [fixButton, fixPanel],
    onOutside: () => setFixOpen(false),
    enabled: fixOpen,
  });
  if (!copy) {
    return null;
  }
  const closePopover = (restoreFocus: boolean) => {
    setFixOpen(false);
    if (restoreFocus) fixButton.current?.focus();
  };
  const onFixEscape = (event: KeyboardEvent<HTMLElement>) => {
    if (!fixOpen || event.key !== "Escape") return;
    event.stopPropagation();
    closePopover(true);
  };
  return (
    <div className="share-tunnel" data-tone={copy.tone}>
      <p className="share-tunnel-headline" role="status">
        <span className="share-tunnel-dot" aria-hidden="true" />
        {copy.headline}
      </p>
      {retry ? <p className="share-tunnel-retry">{retry}</p> : null}
      {copy.contact && status.support_url ? (
        <p className="share-tunnel-retry share-tunnel-contact">
          <a href={status.support_url} target="_blank" rel="noreferrer">
            Contact support or report this{" "}
            <span className="sr-only">(opens in a new tab)</span>
          </a>
        </p>
      ) : null}
      {copy.fix ? (
        <div className="share-tunnel-fix">
          <button
            ref={fixButton}
            type="button"
            className="share-tunnel-fix-btn"
            aria-expanded={fixOpen}
            aria-controls={fixOpen ? fixId : undefined}
            onClick={() =>
              setFixOpen((open) => {
                const next = !open;
                if (next) fixButton.current?.focus();
                return next;
              })
            }
            onKeyDown={onFixEscape}
          >
            {copy.fix.summary}
          </button>
          {fixOpen ? (
            <div
              ref={fixPanel}
              id={fixId}
              className="share-tunnel-fix-popover"
              role="note"
            >
              <p>{copy.fix.body}</p>
              <a
                href={ONLINE_SHARING_GUIDE_URL}
                target="_blank"
                rel="noreferrer"
                onKeyDown={onFixEscape}
              >
                Online sharing guide{" "}
                <span className="sr-only">(opens in a new tab)</span>
              </a>
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
