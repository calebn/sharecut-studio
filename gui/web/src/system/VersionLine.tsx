import { useEffect, useState } from "react";
import { tip } from "../ui/tip";
import { SystemIcon } from "./SystemIcon";

/** How long the New version pill stays open before it folds into the version line. */
export const NEW_VERSION_PILL_MS = 10_000;

export type NewVersionUpdate = {
  id: string;
  label: string | null;
  onListen: () => void;
};

export type VersionLineProps = {
  /** The version this link plays. */
  label: string;
  /** True: the link plays whatever version is current (live glyph). False: pinned. Unknown (not read yet): no glyph. */
  followsLatest?: boolean;
  /** The host paused live updates on an unpinned live link. */
  sharingPaused?: boolean;
  /** The host published while the guest was listening: the label of the new version. */
  update?: NewVersionUpdate;
};

/**
 * The guest header's version line. A following link whose host published
 * shows an accent pill, "New version: X · Listen", for 10 s, then keeps the
 * line with a small accent dot until the guest listens.
 */
export function VersionLine({
  label,
  followsLatest,
  sharingPaused = false,
  update,
}: VersionLineProps) {
  const [folded, setFolded] = useState<string | null>(null);
  const updateId = update?.id ?? null;
  useEffect(() => {
    if (updateId === null) return;
    const id = window.setTimeout(
      () => setFolded(updateId),
      NEW_VERSION_PILL_MS,
    );
    return () => window.clearTimeout(id);
  }, [updateId]);

  const open = folded !== updateId;
  const named = update?.label ? `New version: ${update.label}` : "New version";
  return (
    <span className="sys-version">
      <span role="status" className="sr-only">
        {sharingPaused
          ? "Host paused live updates"
          : update && open
            ? `${named}. Listen`
            : ""}
      </span>
      {update && !sharingPaused ? (
        <button
          type="button"
          className={open ? "sys-version-pill" : "sys-version-line"}
          aria-label={open ? `${named}. Listen` : `${label}. ${named}. Listen`}
          onClick={update.onListen}
          {...tip(open ? undefined : `${named}. Listen`)}
        >
          {open ? (
            <>
              <SystemIcon name="refresh-cw" size={12} />
              <span className="sys-version-pill-text">{named}</span>
              <span className="sys-version-pill-action">
                <span aria-hidden="true">·</span>
                <span>Listen</span>
              </span>
            </>
          ) : (
            <>
              <VersionGlyph followsLatest={followsLatest} />
              <span className="sys-mono">{label}</span>
              <span className="sys-version-dot" aria-hidden="true" />
            </>
          )}
        </button>
      ) : (
        <span className="sys-version-line">
          {sharingPaused ? null : (
            <VersionGlyph followsLatest={followsLatest} />
          )}
          <span className="sys-mono">{label}</span>
          {sharingPaused ? (
            <span
              className="sys-version-paused"
              {...tip("Host paused live updates")}
            >
              <SystemIcon name="pause" size={12} />
              <span>Updates paused</span>
            </span>
          ) : null}
        </span>
      )}
    </span>
  );
}

function VersionGlyph({ followsLatest }: { followsLatest?: boolean }) {
  if (followsLatest === undefined) return null;
  return (
    <span
      role="img"
      aria-label={
        followsLatest ? "Follows the latest version" : "Pinned to this version"
      }
      className="sys-version-glyph"
    >
      <SystemIcon name={followsLatest ? "refresh-cw" : "pin"} size={12} />
    </span>
  );
}
