import {
  type ReactNode,
  type RefObject,
  useEffect,
  useId,
  useRef,
} from "react";
import { COMMANDS_AND_SHORTCUTS } from "../commands/catalog";
import type { ThemePreference } from "../hooks/useTheme";
import { STORAGE_TITLE } from "../projectStorage/StorageSheet";
import { AppearanceControl } from "../system/AppearanceControl";
import type { SystemIconName } from "../system/icons";
import { ScrubField } from "../system/ScrubField";
import { Sheet } from "../system/Sheet";
import { SystemIcon } from "../system/SystemIcon";
import { JOIN_FADE_LIMIT_MAX_MS } from "../types/limits.generated";
import { Button, InlineError } from "../ui";
import { BUSY_REASON } from "../ui/disabledReason";
import { tipUnless } from "../ui/tip";
import {
  AGENT_REVIEW_ALWAYS,
  AGENT_REVIEW_LABEL,
  agentReviewStateCopy,
  waitingCountText,
} from "./agentReview";

export type SettingsSavedIn = {
  folder: string;
  /** Left out where the file manager cannot be opened (the browser). */
  onReveal?: () => void;
  revealing: boolean;
  /** Left out with `onReveal`: the host's folder dialog is a desktop-app feature too. */
  onMove?: () => void;
  onOpenMovedEpisode?: () => void;
  unconfirmed?: { chosenFolder: string; onReloadAndCheck: () => void };
  moving?: boolean;
  error: string | null;
};

const JOIN_FADE_LIMIT_STEP_MS = 5;
const JOIN_FADE_LIMIT_LABEL = "Longest automatic join fade";
const JOIN_FADE_LIMIT_HELP =
  "ShareCut picks each automatic join fade up to this length. Fades you set yourself are not limited.";

export type SettingsJoinFadeLimit = {
  /** Null until the episode's clips have loaded. */
  valueMs: number | null;
  /** The app default the reset dot returns to; unknown until the episode's clips have loaded. */
  defaultMs?: number;
  /** Left out where the person may not edit the episode, with the reason in `readOnlyReason`. */
  onCommit?: (ms: number) => void;
  readOnlyReason?: string;
  saving: boolean;
  error: string | null;
};

export type SettingsPointers = {
  show: boolean;
  onChange: (show: boolean) => void;
};

export type SettingsAgentReview = {
  /** The switch: assistants' edits wait for the host. */
  reviewing: boolean;
  onChange: (review: boolean) => void;
  saving: boolean;
  error: string | null;
  waiting: number;
  onShowWaiting: () => void;
  lastChanged: string | null;
};

const SHOW_POINTERS_LABEL = "Show other people's pointers";

export type SettingsSheetProps = {
  open: boolean;
  onClose: () => void;
  phone: boolean;
  theme: ThemePreference;
  onTheme: (preference: ThemePreference) => void;
  /** Inside a project only. */
  savedIn?: SettingsSavedIn;
  /** Inside a project only. */
  joinFadeLimit?: SettingsJoinFadeLimit;
  /** Inside a project only: whether other people's pointers are drawn on this screen. */
  pointers?: SettingsPointers;
  agentReview?: SettingsAgentReview;
  /** The video encoder opt-in; the host passes it, and it renders nothing when video is off. */
  openH264?: ReactNode;
  /** Host-only video cache usage and cleanup; renders nothing for audio-only episodes or guests. */
  videoStorage?: ReactNode;
  /** Inside a project only. */
  onOpenStorage?: () => void;
  onOpenModels: () => void;
  onOpenSegments: () => void;
  /** Inside a project only. */
  onOpenShortcuts?: () => void;
};

/**
 * A disabled button drops focus (to the page, or to the sheet's close button);
 * give it back when the request ends, so a failure leaves the person on the
 * button that caused it.
 */
function useRestoreFocus(
  working: boolean,
  button: RefObject<HTMLElement | null>,
) {
  const was = useRef(false);
  useEffect(() => {
    const wasWorking = was.current;
    was.current = working;
    if (!wasWorking || working) return;
    const active = document.activeElement;
    if (
      !active ||
      active === document.body ||
      active.closest(".dialog-close")
    ) {
      button.current?.focus();
    }
  }, [working, button]);
}

const KEEP_START = 14;
const KEEP_END = 24;

/** A long folder keeps its start and its last folders; the full path stays in `title`. */
function middleTruncate(path: string): string {
  return path.length <= KEEP_START + KEEP_END + 1
    ? path
    : `${path.slice(0, KEEP_START)}…${path.slice(-KEEP_END)}`;
}

function JoinFadeLimitRow({
  valueMs,
  defaultMs,
  onCommit,
  readOnlyReason,
  saving,
  error,
}: SettingsJoinFadeLimit) {
  const helpId = useId();
  const reasonId = useId();
  return (
    <section
      className="settings-sheet-section"
      aria-label={JOIN_FADE_LIMIT_LABEL}
    >
      <h3 className="settings-sheet-label">{JOIN_FADE_LIMIT_LABEL}</h3>
      <ScrubField
        label={JOIN_FADE_LIMIT_LABEL}
        value={valueMs}
        emptyText="Loading…"
        unit="ms"
        min={0}
        max={JOIN_FADE_LIMIT_MAX_MS}
        step={JOIN_FADE_LIMIT_STEP_MS}
        decimals={0}
        integerOnly
        defaultValue={defaultMs}
        readOnly={!onCommit || saving || valueMs === null}
        describedBy={readOnlyReason ? `${helpId} ${reasonId}` : helpId}
        onCommit={(ms) => onCommit?.(ms)}
      />
      <p id={helpId} className="settings-sheet-help">
        {JOIN_FADE_LIMIT_HELP}
      </p>
      {readOnlyReason ? (
        <p id={reasonId} className="settings-sheet-help">
          {readOnlyReason}
        </p>
      ) : null}
      <InlineError message={error} />
    </section>
  );
}

function NavRow({
  icon,
  label,
  onSelect,
}: {
  icon: SystemIconName;
  label: string;
  onSelect: () => void;
}) {
  return (
    <button type="button" className="settings-sheet-nav" onClick={onSelect}>
      <span className="settings-sheet-nav-label">
        <SystemIcon name={icon} size={16} />
        {label}
      </span>
      <SystemIcon name="chevron-right" size={16} />
    </button>
  );
}

function PointersRow({ show, onChange }: SettingsPointers) {
  const helpId = useId();
  return (
    <section className="settings-sheet-section" aria-label="Collaboration">
      <h3 className="settings-sheet-label">Collaboration</h3>
      <label className="settings-sheet-switch">
        <span>{SHOW_POINTERS_LABEL}</span>
        <input
          type="checkbox"
          role="switch"
          className="sys-adv-switch"
          checked={show}
          aria-checked={show}
          aria-describedby={helpId}
          onChange={(event) => onChange(event.target.checked)}
        />
      </label>
      <p id={helpId} className="settings-sheet-help">
        Playheads and selections still show. Yours is still shared.
      </p>
    </section>
  );
}

function AgentReviewRow({
  reviewing,
  onChange,
  saving,
  error,
  waiting,
  onShowWaiting,
  lastChanged,
}: SettingsAgentReview) {
  const stateId = useId();
  const alwaysId = useId();
  const switchRef = useRef<HTMLInputElement>(null);
  useRestoreFocus(saving, switchRef);
  return (
    <section className="settings-sheet-section" aria-label="AI assistants">
      <h3 className="settings-sheet-label">AI assistants</h3>
      <label className="settings-sheet-switch">
        <span>{AGENT_REVIEW_LABEL}</span>
        <input
          ref={switchRef}
          type="checkbox"
          role="switch"
          className="sys-adv-switch"
          checked={reviewing}
          aria-checked={reviewing}
          aria-describedby={`${stateId} ${alwaysId}`}
          aria-busy={saving || undefined}
          disabled={saving}
          onChange={(event) => onChange(event.target.checked)}
        />
      </label>
      <p id={stateId} className="settings-sheet-help">
        {agentReviewStateCopy(reviewing ? "required" : "off")}
      </p>
      <p id={alwaysId} className="settings-sheet-help">
        {AGENT_REVIEW_ALWAYS}
      </p>
      {waiting > 0 ? (
        <div className="settings-sheet-waiting">
          <span className="settings-sheet-help">
            {waitingCountText(waiting)}
          </span>
          <Button variant="link" onClick={onShowWaiting}>
            Open Review Queue
          </Button>
        </div>
      ) : null}
      {lastChanged ? (
        <p className="settings-sheet-help">{lastChanged}</p>
      ) : null}
      <InlineError message={error} />
    </section>
  );
}

/**
 * Settings from the app menu: Appearance, where the project is saved, the
 * episode's Longest automatic join fade, whether other people's pointers show,
 * and the way into Models, and Commands and shortcuts. A side sheet on desktop and tablet, a bottom sheet as tall as its
 * rows on the phone. Rows act as they change.
 */
export function SettingsSheet({
  open,
  onClose,
  phone,
  theme,
  onTheme,
  savedIn,
  joinFadeLimit,
  pointers,
  agentReview,
  openH264,
  videoStorage,
  onOpenStorage,
  onOpenModels,
  onOpenSegments,
  onOpenShortcuts,
}: SettingsSheetProps) {
  const revealRef = useRef<HTMLButtonElement>(null);
  const moveRef = useRef<HTMLButtonElement>(null);
  const reopenRef = useRef<HTMLButtonElement>(null);
  const movedNoteId = useId();
  const unconfirmed = savedIn?.unconfirmed;
  const reopen = savedIn?.onOpenMovedEpisode ?? unconfirmed?.onReloadAndCheck;
  const revealing = savedIn?.revealing ?? false;
  const moving = savedIn?.moving ?? false;
  const busy = revealing || moving;
  useRestoreFocus(revealing, revealRef);
  useRestoreFocus(moving, reopen ? reopenRef : moveRef);
  return (
    <Sheet
      form={phone ? "bottom" : "end"}
      open={open}
      onClose={onClose}
      title="Settings"
      detent="fit"
      panelClassName="settings-sheet"
      initialFocusRef={reopen ? reopenRef : undefined}
    >
      <div className="settings-sheet-body">
        <section className="settings-sheet-section" aria-label="Appearance">
          <h3 className="settings-sheet-label">Appearance</h3>
          <AppearanceControl value={theme} onChange={onTheme} variant="radio" />
        </section>
        {savedIn ? (
          <section className="settings-sheet-section" aria-label="Saved in">
            <h3 className="settings-sheet-label">Saved in</h3>
            <div className="settings-sheet-saved">
              <span
                className="settings-sheet-path"
                {...tipUnless(savedIn.folder, middleTruncate(savedIn.folder))}
              >
                {middleTruncate(savedIn.folder)}
              </span>
              {reopen || savedIn.onReveal || savedIn.onMove ? (
                <div className="settings-sheet-actions">
                  {reopen ? (
                    <Button
                      ref={reopenRef}
                      aria-describedby={movedNoteId}
                      onClick={reopen}
                    >
                      {unconfirmed ? "Reload and check" : "Open episode"}
                    </Button>
                  ) : (
                    <>
                      {savedIn.onReveal ? (
                        <Button
                          ref={revealRef}
                          disabledReason={busy ? BUSY_REASON : undefined}
                          aria-busy={savedIn.revealing || undefined}
                          onClick={savedIn.onReveal}
                        >
                          {savedIn.revealing
                            ? "Revealing…"
                            : "Reveal in folder"}
                        </Button>
                      ) : null}
                      {savedIn.onMove ? (
                        <Button
                          ref={moveRef}
                          disabledReason={busy ? BUSY_REASON : undefined}
                          aria-busy={moving || undefined}
                          onClick={savedIn.onMove}
                        >
                          {moving ? "Moving…" : "Move…"}
                        </Button>
                      ) : null}
                    </>
                  )}
                </div>
              ) : null}
            </div>
            {reopen ? (
              <p id={movedNoteId} className="settings-sheet-help">
                {unconfirmed
                  ? `The move may have finished. The episode is in ${savedIn.folder} or a subfolder of ${unconfirmed.chosenFolder}. Edits are paused until you reload.`
                  : "The episode moved."}
              </p>
            ) : null}
            <InlineError message={savedIn.error} />
          </section>
        ) : null}
        {joinFadeLimit ? <JoinFadeLimitRow {...joinFadeLimit} /> : null}
        {pointers ? <PointersRow {...pointers} /> : null}
        {agentReview ? <AgentReviewRow {...agentReview} /> : null}
        {openH264}
        {videoStorage}
        <div className="settings-sheet-nav-list">
          {onOpenStorage ? (
            <NavRow
              icon="folder-open"
              label={STORAGE_TITLE}
              onSelect={onOpenStorage}
            />
          ) : null}
          <NavRow
            icon="cloud-download"
            label="Models"
            onSelect={onOpenModels}
          />
          <NavRow
            icon="music"
            label="Segment library"
            onSelect={onOpenSegments}
          />
          {onOpenShortcuts ? (
            <NavRow
              icon="search"
              label={COMMANDS_AND_SHORTCUTS}
              onSelect={onOpenShortcuts}
            />
          ) : null}
        </div>
      </div>
    </Sheet>
  );
}
