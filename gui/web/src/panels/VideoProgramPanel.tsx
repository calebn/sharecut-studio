import { type KeyboardEvent, useCallback, useMemo } from "react";
import { episodeDurationSec, seekLimitSec } from "../audio/proxyMath";
import { seekTransport } from "../commands/seek";
import {
  useVideoProgram,
  type VideoProgramModel,
} from "../hooks/useVideoProgram";
import { useDawStore } from "../state/dawStore";
import { useDaw } from "../state/useDaw";
import {
  Button,
  InlineError,
  Pill,
  SegmentedControl,
  ToggleButton,
} from "../ui";
import { formatTimecodeCompact } from "../utils/time";
import { useHostVideoProjectPath } from "./useHostVideoProjectPath";

const SECTION_LABEL = "Program director";
const GRID_LAYOUT_LABELS: Readonly<Record<string, string>> = {
  split_2up: "2-up",
  grid_3up: "3-up",
  grid_4up: "4-up",
};

function isEditableElement(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  const tag = target.tagName;
  return (
    tag === "INPUT" ||
    tag === "TEXTAREA" ||
    tag === "SELECT" ||
    target.isContentEditable
  );
}

export type VideoProgramPanelProps = {
  readonly onOpenReframe?: (shotId: string, cameraId?: string) => void;
  readonly onOpenMonitor?: (cameraId: string) => void;
};

export function VideoProgramPanelView({
  model,
  onOpenReframe,
  onOpenMonitor,
}: {
  readonly model: VideoProgramModel;
  readonly onOpenReframe?: (shotId: string, cameraId?: string) => void;
  readonly onOpenMonitor?: (cameraId: string) => void;
}) {
  const handleKeyDown = (event: KeyboardEvent<HTMLElement>) => {
    if (
      model.handleSwitchKey({
        code: event.code,
        key: event.key,
        altKey: event.altKey,
        ctrlKey: event.ctrlKey,
        metaKey: event.metaKey,
        shiftKey: event.shiftKey,
        repeat: event.repeat,
        isTextInputFocused: isEditableElement(event.target),
      })
    ) {
      event.preventDefault();
      event.stopPropagation();
    }
  };

  if (!model.visible) {
    if (model.error) {
      return (
        <section className="video-program-panel" aria-label={SECTION_LABEL}>
          <InlineError message={model.error} />
        </section>
      );
    }
    if (model.loading) {
      return (
        <section className="video-program-panel" aria-label={SECTION_LABEL}>
          <p className="video-program-status">Loading program director…</p>
        </section>
      );
    }
    return (
      <section className="video-program-panel" aria-label={SECTION_LABEL}>
        <p className="video-program-status">
          Add video cameras to enable multi-camera program directing.
        </p>
      </section>
    );
  }

  const queue = model.reviewQueue;
  const activeShot = model.activeShot;
  const singleOrUnsyncedNotice =
    model.cameras.length === 1
      ? "Single camera connected. Add a second synced camera for automatic director cuts."
      : model.directShowCard.hiddenReason === "waiting_for_sync"
        ? model.directShowCard.summary
        : null;

  return (
    <section className="video-program-panel" aria-label={SECTION_LABEL}>
      <div
        className="video-program-deck"
        role="toolbar"
        aria-label="Program switching controls"
        tabIndex={-1}
        onKeyDown={handleKeyDown}
      >
        <div className="video-program-header">
          <div className="video-program-heading">
            <h3 className="video-program-title">{SECTION_LABEL}</h3>
            <span className="video-program-shortcuts">
              Shortcuts: 1–9 switch · Alt+1–9 preview · W wide · G grid · Esc
              end
            </span>
          </div>

          <div className="video-program-toolbar">
            <SegmentedControl label="Director mode">
              {model.modeOptions.map((option) => (
                <ToggleButton
                  key={option.mode}
                  quiet
                  pressed={option.selected}
                  title={option.description}
                  onClick={() => model.setProgramMode(option.mode)}
                >
                  {option.label}
                </ToggleButton>
              ))}
            </SegmentedControl>

            {model.toolbar.livePinBanner ? (
              <div className="video-program-live-banner">
                <Pill tone="warning">{model.toolbar.livePinBanner}</Pill>
                <Button onClick={() => model.endLivePin()}>End pin</Button>
              </div>
            ) : null}

            {model.toolbar.previewBanner ? (
              <div className="video-program-live-banner">
                <Pill tone="neutral">{model.toolbar.previewBanner}</Pill>
                <Button onClick={() => model.clearPreview()}>
                  Clear preview
                </Button>
              </div>
            ) : null}
          </div>
        </div>

        {model.angleStrip.visible ? (
          <div
            className="video-program-angle-strip"
            role="group"
            aria-label="Camera angle strip"
          >
            {model.angleStrip.items.map((item) => {
              const clickHandler =
                item.tileKind === "wide"
                  ? () => model.triggerWide()
                  : item.tileKind === "grid"
                    ? () => model.triggerGridCycle()
                    : () => {
                        if (item.cameraIndex !== null) {
                          model.triggerCameraAngle(item.cameraIndex);
                        }
                      };
              return (
                <ToggleButton
                  key={item.id}
                  pressed={item.isActive}
                  disabledReason={
                    item.disabled ? "Waiting for camera sync." : undefined
                  }
                  aria-label={item.ariaLabel}
                  onClick={clickHandler}
                >
                  <span className="video-program-tile-content">
                    {item.hotkeyHint ? (
                      <span className="video-program-hotkey">
                        {item.hotkeyHint}
                      </span>
                    ) : null}
                    <span>
                      {item.gridLayout
                        ? `${item.label} (${GRID_LAYOUT_LABELS[item.gridLayout] ?? item.gridLayout})`
                        : item.label}
                    </span>
                    {item.isLivePinned ? (
                      <Pill tone="warning">Live pin</Pill>
                    ) : item.isPreviewing ? (
                      <Pill tone="audition">Preview</Pill>
                    ) : item.statusLabel ? (
                      <Pill tone="neutral">{item.statusLabel}</Pill>
                    ) : null}
                  </span>
                </ToggleButton>
              );
            })}
          </div>
        ) : null}
      </div>

      {model.directShowCard.visible ? (
        <div
          className="video-program-onboarding"
          role="region"
          aria-label={model.directShowCard.title}
        >
          <div className="video-program-onboarding-copy">
            <h4 className="video-program-card-title">
              {model.directShowCard.title}
            </h4>
            <p className="video-program-card-summary">
              {model.directShowCard.summary}
            </p>
          </div>
          <div className="video-program-onboarding-actions">
            <Button onClick={() => model.directTheShow()}>
              {model.directShowCard.ctaLabel}
            </Button>
            <Button onClick={() => model.dismissCard()}>
              {model.directShowCard.secondaryLabel}
            </Button>
          </div>
        </div>
      ) : singleOrUnsyncedNotice ? (
        <p className="video-program-status" role="status">
          {singleOrUnsyncedNotice}
        </p>
      ) : null}

      {queue ? (
        <div
          className="video-program-review-bar"
          role="region"
          aria-label="Director review queue"
        >
          <span className="video-program-review-label">
            {queue.bannerLabel}
          </span>
          <div className="video-program-review-actions">
            <Button
              disabledReason={
                !queue.canPrev ? "At the first unreviewed switch." : undefined
              }
              onClick={() => model.stepReview("prev")}
            >
              Prev switch
            </Button>
            <Button
              disabledReason={
                queue.unreviewedCount === 0
                  ? "No unreviewed switches left."
                  : undefined
              }
              onClick={() => model.jumpNextUnreviewed()}
            >
              Next unreviewed
            </Button>
            <Button
              disabledReason={
                queue.unreviewedCount === 0
                  ? "All director switches are already reviewed."
                  : undefined
              }
              onClick={() => model.markAllReviewed()}
            >
              Mark all reviewed
            </Button>
          </div>
        </div>
      ) : null}

      {model.shots.length > 0 ? (
        <div
          className="video-program-shot-list"
          role="group"
          aria-label="Program shots"
        >
          {model.shots.map((shot) => {
            const selected = activeShot?.shotId === shot.shotId;
            return (
              <ToggleButton
                key={shot.shotId}
                quiet
                pressed={selected}
                onClick={() => model.selectShot(shot.shotId)}
              >
                {`${formatTimecodeCompact(shot.startSec)}–${formatTimecodeCompact(shot.endSec)} · ${shot.origin === "pinned" ? "Pinned" : "Auto"}`}
              </ToggleButton>
            );
          })}
        </div>
      ) : null}

      {model.inspector.visible ? (
        <div
          className="video-program-inspector"
          role="region"
          aria-label="Shot inspector"
        >
          <div className="video-program-inspector-header">
            <div className="video-program-inspector-titles">
              <h4 className="video-program-card-title">
                {model.inspector.hasShot
                  ? `${model.inspector.heading}: ${model.inspector.title}`
                  : model.inspector.title}
              </h4>
              {model.inspector.hasShot ? (
                <span className="video-program-readout">
                  {`${model.inspector.durationLabel} · ${model.inspector.origin === "pinned" ? "Pinned" : "Auto"}`}
                </span>
              ) : null}
            </div>
            <div className="video-program-inspector-badges">
              {model.inspector.lockBadge ? (
                <Pill tone={model.inspector.pinned ? "warning" : "neutral"}>
                  {model.inspector.lockBadge}
                </Pill>
              ) : null}
              {model.inspector.reviewed ? (
                <Pill tone="ok">Reviewed</Pill>
              ) : null}
            </div>
          </div>

          <div className="video-program-why">
            <span className="video-program-why-label">
              {model.inspector.whyHeading}:
            </span>{" "}
            <span className="video-program-why-text">
              {model.inspector.explanation}
            </span>
          </div>

          {model.inspector.detail ? (
            <div className="video-program-detail">
              {model.inspector.detail}
              {model.inspector.lockStatus
                ? ` · ${model.inspector.lockStatus}`
                : ""}
            </div>
          ) : null}

          {model.inspector.hasShot && activeShot ? (
            <>
              {model.cameras.length > 1 ? (
                <div className="video-program-reangle">
                  <span className="video-program-why-label">Re-angle shot</span>
                  <SegmentedControl label="Re-angle shot">
                    {model.cameras.map((cam) => (
                      <ToggleButton
                        key={cam.cameraId}
                        quiet
                        pressed={activeShot.cameraId === cam.cameraId}
                        disabledReason={
                          !cam.synced ? "Waiting for camera sync." : undefined
                        }
                        onClick={() =>
                          model.reangleShot(activeShot.shotId, cam.cameraId)
                        }
                      >
                        {cam.label}
                      </ToggleButton>
                    ))}
                  </SegmentedControl>
                </div>
              ) : null}
              <div className="video-program-inspector-actions">
                <Button onClick={() => model.toggleShotPin(activeShot.shotId)}>
                  {model.inspector.canUnpin ? "Unpin shot" : "Pin shot"}
                </Button>
                {model.inspector.canMarkReviewed ? (
                  <Button
                    onClick={() => model.markShotReviewed(activeShot.shotId)}
                  >
                    Mark shot reviewed
                  </Button>
                ) : null}
                {onOpenMonitor ? (
                  <Button
                    disabledReason={
                      !activeShot.cameraId
                        ? "This shot has no camera assigned."
                        : undefined
                    }
                    onClick={() => {
                      if (activeShot.cameraId) {
                        onOpenMonitor(activeShot.cameraId);
                      }
                    }}
                  >
                    Open Monitor
                  </Button>
                ) : null}
                {onOpenReframe ? (
                  <Button
                    onClick={() =>
                      onOpenReframe(
                        activeShot.shotId,
                        activeShot.cameraId ?? undefined,
                      )
                    }
                  >
                    Reframe shot
                  </Button>
                ) : null}
              </div>
            </>
          ) : null}
        </div>
      ) : null}

      {model.notice ? (
        <output className="video-program-notice" aria-live="polite">
          {model.notice}
        </output>
      ) : null}

      <InlineError message={model.error} />
    </section>
  );
}

function VideoProgramPanelHost({
  projectPath,
  onOpenReframe,
  onOpenMonitor,
}: {
  readonly projectPath: string;
  readonly onOpenReframe?: (shotId: string, cameraId?: string) => void;
  readonly onOpenMonitor?: (cameraId: string) => void;
}) {
  const isPlaying = useDaw((s) => s.isPlaying);
  const projectTracks = useDaw((s) => s.project?.tracks);
  const project = useDaw((s) => s.project);
  const rawLimit = seekLimitSec(project);
  const fallbackDur = episodeDurationSec(project);
  const resolvedDur =
    Number.isFinite(rawLimit) && rawLimit > 0 ? rawLimit : fallbackDur;
  const durationSec =
    Number.isFinite(resolvedDur) && resolvedDur > 0 ? resolvedDur : undefined;
  const readPlayheadSec = useCallback(
    () => useDawStore.getState().playheadSec,
    [],
  );
  const handleSeek = useCallback((sec: number) => {
    void seekTransport(sec, null);
  }, []);

  const trackSpeakerById = useMemo(() => {
    const map: Record<string, string> = {};
    if (projectTracks) {
      for (const track of projectTracks) {
        const label = track.speaker?.trim() || track.label?.trim();
        if (track.id && label) {
          map[track.id] = label;
        }
      }
    }
    return map;
  }, [projectTracks]);

  const model = useVideoProgram({
    enabled: true,
    projectPath,
    isPlaying,
    durationSec,
    trackSpeakerById,
    getPlayheadSec: readPlayheadSec,
    onSeek: handleSeek,
  });

  return (
    <VideoProgramPanelView
      model={model}
      onOpenReframe={onOpenReframe}
      onOpenMonitor={onOpenMonitor}
    />
  );
}

/**
 * Host-only Video Program Director & Live Switching panel: renders nothing
 * when video is disabled, for guests, or on Home.
 */
export function VideoProgramPanel({
  onOpenReframe,
  onOpenMonitor,
}: VideoProgramPanelProps = {}) {
  const hostPath = useHostVideoProjectPath();
  return hostPath !== null ? (
    <VideoProgramPanelHost
      projectPath={hostPath}
      onOpenReframe={onOpenReframe}
      onOpenMonitor={onOpenMonitor}
    />
  ) : null;
}
