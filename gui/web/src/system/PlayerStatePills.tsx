import { type MouseEvent, useId } from "react";
import type { LiveSyncStatus } from "../state/liveReviewSync";
import { Button, Pill } from "../ui";
import { tip } from "../ui/tip";
import { MIX_FAILED_HINT, MIX_FAILED_LABEL } from "../utils/staleRender";
import type { PlayerProps } from "./Player";
import { SystemIcon } from "./SystemIcon";

export type MixActionProp = {
  /** Live sync status for an unpinned live review guest (absent for hosts and pinned links). */
  liveSync?: LiveSyncStatus;
  mixAction?: {
    kind: "retry" | "refresh";
    reason?: string;
    onAction: () => void;
  };
};

type StatePillsProps = Pick<
  PlayerProps,
  | "solo"
  | "state"
  | "errorLabel"
  | "guest"
  | "liveSync"
  | "following"
  | "onUnfollow"
  | "onClearSolo"
  | "onRetry"
  | "mixAction"
> & { soloId: string };

/** Status pills shared by the collapsed, expanded and dock Players. */
export function PlayerStatePills({
  soloId,
  solo,
  state,
  errorLabel = "Audio error",
  guest,
  liveSync,
  following,
  onUnfollow,
  onClearSolo,
  onRetry,
  mixAction,
}: StatePillsProps) {
  const clearSolo = (event: MouseEvent<HTMLButtonElement>) => {
    const button = event.currentTarget;
    const host = button.closest(".sys-player-host, .sys-player--expanded");
    onClearSolo?.();
    host
      ?.querySelector<HTMLElement>(".sys-play-btn")
      ?.focus({ preventScroll: true });
  };
  const failureId = useId();
  const followingLabel = following ? `Following ${following.name}` : "";
  const spokenLabel = following
    ? `Following ${following.srName ?? following.name}`
    : "";
  return (
    <>
      <span className="sr-only" aria-live="polite" data-follow-detail>
        {following?.detail ?? spokenLabel}
      </span>
      {following ? (
        <Pill
          className="sys-player-pill sys-player-following"
          tip={
            following.detail
              ? `${followingLabel} · ${following.detail}`
              : { text: followingLabel, drawnOnly: true }
          }
        >
          <SystemIcon name="locate-fixed" size={12} />
          <span className="sys-player-pill-text" aria-hidden>
            {followingLabel}
          </span>
          <span className="sr-only">{spokenLabel}</span>
          {following.detail ? (
            <span className="sys-player-pill-detail" aria-hidden>
              · {following.detail}
            </span>
          ) : null}
          {following.detail && onUnfollow ? (
            <button
              type="button"
              className="sys-pill-x"
              aria-label={`Stop following ${following.srName ?? following.name}`}
              onClick={onUnfollow}
              {...tip("Stop following")}
            >
              <SystemIcon name="x" size={12} />
            </button>
          ) : null}
        </Pill>
      ) : null}
      {solo && !guest ? (
        <span id={soloId} hidden>
          {solo.detail}
        </span>
      ) : null}
      {solo && !guest ? (
        <Pill className="sys-player-pill sys-player-solo" tip={solo.detail}>
          <SystemIcon name="headphones" size={12} />
          <span className="sys-player-pill-text">Solo {solo.label}</span>
          {onClearSolo ? (
            <button
              type="button"
              className="sys-pill-x"
              aria-label="Clear solo"
              onClick={clearSolo}
              {...tip({ text: "Clear solo", drawnOnly: true })}
            >
              <SystemIcon name="x" size={12} />
            </button>
          ) : null}
        </Pill>
      ) : null}
      {state === "mix-updating" ? (
        <Pill
          className="sys-player-pill sys-player-mix"
          tip={{ text: "Updating mix", drawnOnly: true }}
        >
          <SystemIcon name="progress-ring" size={12} progress={0.3} />
          <span className="sys-player-pill-text">Updating mix</span>
        </Pill>
      ) : null}
      {liveSync === "offline" ? (
        <Pill
          tone="warning"
          className="sys-player-pill sys-player-sync sys-player-sync--offline"
          tip={{ text: "Offline — playing last version", drawnOnly: true }}
        >
          <SystemIcon name="cloud-off" size={12} />
          <span className="sys-player-pill-text">
            Offline — playing last version
          </span>
        </Pill>
      ) : liveSync === "updating" && state !== "mix-updating" ? (
        <Pill
          className="sys-player-pill sys-player-sync sys-player-sync--updating"
          tip={{ text: "Updating…", drawnOnly: true }}
        >
          <SystemIcon name="progress-ring" size={12} progress={0.3} />
          <span className="sys-player-pill-text">Updating…</span>
        </Pill>
      ) : liveSync === "synced" &&
        (state === undefined || state === "ready") ? (
        <Pill
          className="sys-player-pill sys-player-sync sys-player-sync--synced"
          tip="Synced with live episode"
        >
          <SystemIcon name="check" size={12} />
          <span className="sys-player-pill-text">Synced</span>
        </Pill>
      ) : null}
      {mixAction?.kind === "retry" ? (
        <>
          <span id={failureId} hidden>
            {`${MIX_FAILED_HINT} ${mixAction.reason ?? ""}`.trim()}
          </span>
          <Pill
            className="sys-player-pill sys-pill--danger"
            tip={`${MIX_FAILED_HINT} ${mixAction.reason ?? ""}`.trim()}
            describedBy={failureId}
          >
            <SystemIcon name="octagon-alert" size={12} />
            <span className="sys-player-pill-text">{MIX_FAILED_LABEL}</span>
          </Pill>
          <Button
            variant="link"
            className="sys-player-retry sys-player-mix-action"
            aria-label="Retry mix update"
            onClick={mixAction.onAction}
          >
            Retry
          </Button>
        </>
      ) : null}
      {mixAction?.kind === "refresh" ? (
        <Button
          variant="link"
          className="sys-player-retry sys-player-mix-action"
          // Readiness also has a "Refresh mix"; no two controls share a name.
          aria-label="Refresh mix now"
          onClick={mixAction.onAction}
        >
          Refresh mix
        </Button>
      ) : null}
      {state === "error" ? (
        <>
          <Pill
            className="sys-player-pill sys-pill--danger"
            tip={{ text: errorLabel, drawnOnly: true }}
          >
            <SystemIcon name="octagon-alert" size={12} />
            <span className="sys-player-pill-text">{errorLabel}</span>
          </Pill>
          <Button variant="link" className="sys-player-retry" onClick={onRetry}>
            Retry
          </Button>
        </>
      ) : null}
    </>
  );
}
