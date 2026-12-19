import { type RefObject, useEffect, useId, useRef } from "react";
import { useModels } from "../models";
import { Button, InlineConfirm, InlineError } from "../ui";
import { BUSY_REASON } from "../ui/disabledReason";
import { type OpenH264Action, useOpenH264 } from "./useOpenH264";

const SECTION_LABEL = "Video encoder";
const SWITCH_LABEL = "Use Cisco OpenH264 for video export";
const CONFIRM_PROMPT =
  "Turn on OpenH264? ShareCut will download Cisco's OpenH264 binary from Cisco. Cisco's binary license applies to it.";
const LICENSE_LABEL = "Cisco's binary license";
const BUSY_TEXT: Record<OpenH264Action, string> = {
  enable: "Downloading and verifying the Cisco OpenH264 binary…",
  disable: "Turning off…",
  uninstall: "Uninstalling…",
};

function isHttps(url: string): boolean {
  return url.startsWith("https://");
}

/** A disabled switch or a closed confirm row drops focus to the page; give it back to the switch. */
function useRestoreSwitchFocus(
  away: boolean,
  target: RefObject<HTMLInputElement | null>,
) {
  const was = useRef(false);
  useEffect(() => {
    const wasAway = was.current;
    was.current = away;
    if (!wasAway || away) return;
    const active = document.activeElement;
    if (
      !active ||
      active === document.body ||
      active.closest(".dialog-close")
    ) {
      target.current?.focus();
    }
  }, [away, target]);
}

function OpenH264Panel() {
  const model = useOpenH264(true);
  const { view, busy, confirming, error } = model;
  const helpId = useId();
  const switchRef = useRef<HTMLInputElement>(null);
  const working = busy !== null;
  useRestoreSwitchFocus(working || confirming, switchRef);
  if (view === null && error === null) return null;
  if (view !== null && !view.visible) return null;
  return (
    <section
      className="settings-sheet-section settings-sheet-video-encoder"
      aria-label={SECTION_LABEL}
      aria-busy={working || undefined}
    >
      <h3 className="settings-sheet-label">{SECTION_LABEL}</h3>
      {view ? (
        <>
          <label className="settings-sheet-switch">
            <span>{SWITCH_LABEL}</span>
            <input
              ref={switchRef}
              type="checkbox"
              role="switch"
              className="sys-adv-switch"
              checked={view.toggle_checked}
              aria-checked={view.toggle_checked}
              aria-describedby={helpId}
              disabled={!view.toggle_enabled || working}
              onChange={(event) =>
                event.target.checked ? model.requestEnable() : model.disable()
              }
            />
          </label>
          <p id={helpId} className="settings-sheet-help">
            {busy ? (
              <span role="status">{BUSY_TEXT[busy]}</span>
            ) : (
              <>
                <strong>{view.status_badge}.</strong> {view.detail_text}
              </>
            )}
          </p>
          <p className="settings-sheet-help">
            {view.attribution_text}{" "}
            {isHttps(view.license_url) ? (
              <a
                href={view.license_url}
                target="_blank"
                rel="noopener noreferrer"
              >
                {LICENSE_LABEL}
              </a>
            ) : null}
          </p>
          {confirming ? (
            <InlineConfirm
              prompt={CONFIRM_PROMPT}
              keepLabel="Not now"
              actionLabel="Download and turn on"
              onKeep={model.cancelConfirm}
              onConfirm={model.confirmEnable}
            />
          ) : null}
          {view.can_uninstall ? (
            <div className="settings-sheet-actions">
              <Button
                disabledReason={working ? BUSY_REASON : undefined}
                onClick={model.uninstall}
              >
                Uninstall
              </Button>
            </div>
          ) : null}
        </>
      ) : null}
      <InlineError message={error} />
    </section>
  );
}

/**
 * Settings → Video encoder: the opt-in for Cisco's OpenH264. It reads the host
 * only when video is on, and shows nothing for an audio-only install or a
 * computer that cannot use it.
 */
export function OpenH264Section() {
  return useModels().video ? <OpenH264Panel /> : null;
}
