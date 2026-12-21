import { type ReactNode, useId, useMemo } from "react";
import type {
  LowerThirdAlignWire,
  OverlayCanvasAspect,
  OverlayEntryResponse,
  OverlayKindWire,
} from "../api";
import {
  useVideoOverlays,
  type VideoOverlayEditDraft,
  type VideoOverlaySpeakerOption,
  type VideoOverlaysModel,
} from "../hooks/useVideoOverlays";
import { useViewportClass } from "../hooks/useViewportClass";
import { useDawStore } from "../state/dawStore";
import { useDaw } from "../state/useDaw";
import {
  Button,
  InlineError,
  Pill,
  SegmentedControl,
  ToggleButton,
} from "../ui";
import { BUSY_REASON } from "../ui/disabledReason";
import type { PillTone } from "../ui/pillClassName";
import {
  extractTrackSpeakerOptions,
  formatPlayheadRange,
  overlayPreviewSeekSec,
  resolveOverlayRefLabel,
} from "../video/videoOverlaysDraft";
import { useHostVideoProjectPath } from "./useHostVideoProjectPath";

const SECTION_LABEL = "Video overlays";

const KIND_OPTIONS: readonly {
  readonly id: OverlayKindWire;
  readonly label: string;
}[] = [
  { id: "lower_third", label: "Lower third" },
  { id: "broll", label: "B-Roll" },
  { id: "still", label: "Still" },
];

const ASPECT_OPTIONS: readonly {
  readonly id: OverlayCanvasAspect;
  readonly label: string;
}[] = [
  { id: "16:9", label: "16:9" },
  { id: "9:16", label: "9:16" },
  { id: "1:1", label: "1:1" },
  { id: "4:5", label: "4:5" },
];

const ALIGNMENT_OPTIONS: readonly {
  readonly id: LowerThirdAlignWire;
  readonly label: string;
}[] = [
  { id: "left", label: "Left" },
  { id: "center", label: "Center" },
  { id: "right", label: "Right" },
];

function kindLabel(kind: OverlayKindWire): string {
  if (kind === "broll") return "B-Roll";
  if (kind === "still") return "Still";
  return "Lower third";
}

function kindTone(kind: OverlayKindWire): PillTone {
  if (kind === "lower_third") return "ok";
  if (kind === "broll") return "audition";
  return "neutral";
}

function overlaySummary(
  overlay: OverlayEntryResponse,
  speakerOptions?: readonly VideoOverlaySpeakerOption[],
): string {
  const parts = [
    resolveOverlayRefLabel(overlay, speakerOptions),
    `${overlay.start_sec.toFixed(1)}s–${overlay.end_sec.toFixed(1)}s`,
    `z:${overlay.z}`,
  ];
  if (overlay.media_path) {
    parts.push(overlay.media_path);
  }
  return parts.join(" · ");
}

function OverlayInlineEditForm({
  overlay,
  editDraft,
  speakerOptions,
  isPhone,
  busy,
  editValidationError,
  onSetRef,
  onSetStartText,
  onSetEndText,
  onSetZText,
  onSave,
  onCancel,
}: {
  readonly overlay: OverlayEntryResponse;
  readonly editDraft: VideoOverlayEditDraft;
  readonly speakerOptions?: readonly VideoOverlaySpeakerOption[];
  readonly isPhone: boolean;
  readonly busy: boolean;
  readonly editValidationError: string | null;
  readonly onSetRef: (value: string) => void;
  readonly onSetStartText: (value: string) => void;
  readonly onSetEndText: (value: string) => void;
  readonly onSetZText: (value: string) => void;
  readonly onSave: () => void;
  readonly onCancel: () => void;
}) {
  const refId = useId();
  const startId = useId();
  const endId = useId();
  const zId = useId();
  const saveDisabledReason = busy
    ? BUSY_REASON
    : (editValidationError ?? undefined);

  return (
    <form
      className="video-overlays-edit-form"
      aria-label={`Edit overlay ${overlay.id}`}
      onSubmit={(event) => {
        event.preventDefault();
        onSave();
      }}
    >
      <div className="video-overlays-row">
        <label className="video-overlays-field" htmlFor={refId}>
          <span>
            {overlay.kind === "lower_third" ? "Speaker ID" : "Media ID"}
          </span>
          <input
            id={refId}
            className="video-overlays-input"
            type="text"
            value={editDraft.ref}
            onChange={(event) => onSetRef(event.target.value)}
          />
        </label>
        <label className="video-overlays-field" htmlFor={startId}>
          <span>Start (s)</span>
          <input
            id={startId}
            className="video-overlays-input"
            type="number"
            min="0"
            step="0.1"
            value={editDraft.startText}
            onChange={(event) => onSetStartText(event.target.value)}
          />
        </label>
        <label className="video-overlays-field" htmlFor={endId}>
          <span>End (s)</span>
          <input
            id={endId}
            className="video-overlays-input"
            type="number"
            min="0"
            step="0.1"
            value={editDraft.endText}
            onChange={(event) => onSetEndText(event.target.value)}
          />
        </label>
        {isPhone ? null : (
          <label className="video-overlays-field" htmlFor={zId}>
            <span>Layer z</span>
            <input
              id={zId}
              className="video-overlays-input"
              type="number"
              min="0"
              step="1"
              value={editDraft.zText}
              onChange={(event) => onSetZText(event.target.value)}
            />
          </label>
        )}
      </div>
      {isPhone && overlay.z > 0 ? (
        <p className="video-overlays-meta">
          Phone uses a single overlay row; saving moves this overlay to row 0.
        </p>
      ) : null}
      {overlay.kind === "lower_third" &&
      speakerOptions &&
      speakerOptions.length > 0 ? (
        <div
          className="video-overlays-row"
          role="group"
          aria-label="Speaker quick-pick"
        >
          {speakerOptions.map((opt) => (
            <ToggleButton
              key={opt.id}
              quiet
              type="button"
              pressed={editDraft.ref.trim() === opt.id}
              disabledReason={busy ? BUSY_REASON : undefined}
              onClick={() => onSetRef(opt.id)}
            >
              {opt.label}
            </ToggleButton>
          ))}
        </div>
      ) : null}
      <div className="video-overlays-actions">
        <Button type="submit" disabledReason={saveDisabledReason}>
          Save
        </Button>
        <Button type="button" onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </form>
  );
}

export type VideoOverlaysPanelProps = {
  readonly onPreviewInMonitor?: (seekSec: number) => void;
  readonly emptyFallback?: ReactNode;
  readonly isPhone?: boolean;
};

export function VideoOverlaysPanelView({
  model,
  onPreviewInMonitor,
  speakerOptions,
  getPlayheadSec,
}: {
  readonly model: VideoOverlaysModel;
  readonly onPreviewInMonitor?: (seekSec: number) => void;
  readonly speakerOptions?: readonly VideoOverlaySpeakerOption[];
  readonly getPlayheadSec?: () => number;
}) {
  const refInputId = useId();
  const startInputId = useId();
  const endInputId = useId();
  const zInputId = useId();
  const mediaInputId = useId();
  const displayNameInputId = useId();
  const subtitleInputId = useId();
  const alignmentSelectId = useId();
  const layoutTimeInputId = useId();
  const layoutAspectSelectId = useId();

  const { draft, brandTemplate } = model;
  const isLowerThird = draft.kind === "lower_third";
  const addDisabledReason = model.busy
    ? BUSY_REASON
    : (model.addValidationError ?? undefined);
  const layoutDisabledReason = model.busy
    ? BUSY_REASON
    : (model.layoutValidationError ?? undefined);

  return (
    <section
      className="video-overlays-panel"
      aria-label={SECTION_LABEL}
      aria-busy={model.busy || model.loading || undefined}
    >
      <div className="video-overlays-header">
        <div className="video-overlays-row">
          <h3 className="video-overlays-title">{SECTION_LABEL}</h3>
          <Pill>{`${model.overlays.length} total`}</Pill>
          {model.isPhone ? <Pill>Single row</Pill> : null}
        </div>
        <Button
          disabledReason={
            model.busy || model.loading ? "Refreshing overlays." : undefined
          }
          onClick={() => void model.refresh()}
        >
          Refresh overlays
        </Button>
      </div>

      {brandTemplate ? (
        <p className="video-overlays-meta">
          {`Brand template: ${brandTemplate.name} · ${brandTemplate.font_family} · ${brandTemplate.lower_third_duration_sec.toFixed(1)}s lower third`}
        </p>
      ) : null}

      {model.overlays.length > 0 ? (
        <ul className="video-overlays-list" aria-label="Overlay timeline items">
          {model.overlays.map((overlay) => {
            const isEditing =
              model.editingOverlayId === overlay.id && model.editDraft !== null;
            return (
              <li key={overlay.id} className="video-overlays-card">
                <div className="video-overlays-card-header">
                  <div className="video-overlays-row">
                    <Pill tone={kindTone(overlay.kind)}>
                      {kindLabel(overlay.kind)}
                    </Pill>
                    <span className="video-overlays-meta">
                      {overlaySummary(overlay, speakerOptions)}
                    </span>
                  </div>
                  <div className="video-overlays-actions">
                    {onPreviewInMonitor ? (
                      <Button
                        aria-label={`Preview overlay ${overlay.id} in Monitor`}
                        onClick={() =>
                          onPreviewInMonitor(
                            overlayPreviewSeekSec(
                              overlay.start_sec,
                              overlay.end_sec,
                            ),
                          )
                        }
                      >
                        Preview
                      </Button>
                    ) : null}
                    <Button
                      aria-label={`Edit overlay ${overlay.id}`}
                      disabledReason={model.busy ? BUSY_REASON : undefined}
                      onClick={() => model.startEditingOverlay(overlay.id)}
                    >
                      Edit
                    </Button>
                    <Button
                      aria-label={`Remove overlay ${overlay.id}`}
                      disabledReason={model.busy ? BUSY_REASON : undefined}
                      onClick={() => void model.removeOverlay(overlay.id)}
                    >
                      Remove
                    </Button>
                  </div>
                </div>
                {isEditing && model.editDraft ? (
                  <OverlayInlineEditForm
                    overlay={overlay}
                    editDraft={model.editDraft}
                    speakerOptions={speakerOptions}
                    isPhone={model.isPhone}
                    busy={model.busy}
                    editValidationError={model.editValidationError}
                    onSetRef={model.setEditRef}
                    onSetStartText={model.setEditStartText}
                    onSetEndText={model.setEditEndText}
                    onSetZText={model.setEditZText}
                    onSave={() => void model.saveOverlayEdit()}
                    onCancel={() => model.cancelEditingOverlay()}
                  />
                ) : null}
              </li>
            );
          })}
        </ul>
      ) : (
        <p className="video-overlays-empty">
          No video overlays on this timeline yet.
        </p>
      )}

      <form
        className="video-overlays-section"
        aria-label="Add video overlay"
        onSubmit={(event) => {
          event.preventDefault();
          void model.addOverlay();
        }}
      >
        <h4 className="video-overlays-section-title">Add overlay</h4>
        <div className="video-overlays-row">
          <SegmentedControl label="Overlay kind" role="radiogroup">
            {KIND_OPTIONS.map((option) => (
              <ToggleButton
                key={option.id}
                quiet
                role="radio"
                aria-checked={draft.kind === option.id}
                pressed={draft.kind === option.id}
                onClick={() => model.setKind(option.id)}
              >
                {option.label}
              </ToggleButton>
            ))}
          </SegmentedControl>
        </div>

        <div className="video-overlays-row">
          <label className="video-overlays-field" htmlFor={refInputId}>
            <span>{isLowerThird ? "Speaker ID" : "Media ID"}</span>
            <input
              id={refInputId}
              className="video-overlays-input"
              type="text"
              value={draft.ref}
              onChange={(event) => model.setRef(event.target.value)}
            />
          </label>
          <label className="video-overlays-field" htmlFor={startInputId}>
            <span>Start (s)</span>
            <input
              id={startInputId}
              className="video-overlays-input"
              type="number"
              min="0"
              step="0.1"
              value={draft.startText}
              onChange={(event) => model.setStartText(event.target.value)}
            />
          </label>
          <label className="video-overlays-field" htmlFor={endInputId}>
            <span>End (s)</span>
            <input
              id={endInputId}
              className="video-overlays-input"
              type="number"
              min="0"
              step="0.1"
              value={draft.endText}
              onChange={(event) => model.setEndText(event.target.value)}
            />
          </label>
          {model.isPhone ? null : (
            <label className="video-overlays-field" htmlFor={zInputId}>
              <span>Row (z)</span>
              <input
                id={zInputId}
                className="video-overlays-input"
                type="number"
                min="0"
                step="1"
                value={draft.zText}
                onChange={(event) => model.setZText(event.target.value)}
              />
            </label>
          )}
          {getPlayheadSec ? (
            <Button
              type="button"
              onClick={() => {
                const range = formatPlayheadRange(
                  getPlayheadSec(),
                  brandTemplate?.lower_third_duration_sec,
                );
                model.setStartText(range.startText);
                model.setEndText(range.endText);
              }}
            >
              Use playhead
            </Button>
          ) : null}
        </div>

        {isLowerThird && speakerOptions && speakerOptions.length > 0 ? (
          <div
            className="video-overlays-row"
            role="group"
            aria-label="Speaker quick-pick"
          >
            {speakerOptions.map((sp) => (
              <Button
                key={sp.id}
                type="button"
                onClick={() => {
                  model.setRef(sp.id);
                  model.setDisplayName(sp.label);
                }}
              >
                {sp.label}
              </Button>
            ))}
          </div>
        ) : null}

        {isLowerThird ? (
          <div className="video-overlays-row">
            <label
              className="video-overlays-field"
              htmlFor={displayNameInputId}
            >
              <span>Display name</span>
              <input
                id={displayNameInputId}
                className="video-overlays-input"
                type="text"
                value={draft.displayName}
                onChange={(event) => model.setDisplayName(event.target.value)}
              />
            </label>
            <label className="video-overlays-field" htmlFor={subtitleInputId}>
              <span>Subtitle</span>
              <input
                id={subtitleInputId}
                className="video-overlays-input"
                type="text"
                value={draft.subtitle}
                onChange={(event) => model.setSubtitle(event.target.value)}
              />
            </label>
            <label className="video-overlays-field" htmlFor={alignmentSelectId}>
              <span>Alignment</span>
              <select
                id={alignmentSelectId}
                className="video-overlays-input"
                value={draft.alignment}
                onChange={(event) =>
                  model.setAlignment(event.target.value as LowerThirdAlignWire)
                }
              >
                {ALIGNMENT_OPTIONS.map((option) => (
                  <option key={option.id} value={option.id}>
                    {option.label}
                  </option>
                ))}
              </select>
            </label>
          </div>
        ) : (
          <div className="video-overlays-row">
            <label className="video-overlays-field" htmlFor={mediaInputId}>
              <span>Media asset</span>
              <input
                id={mediaInputId}
                className="video-overlays-input"
                type="text"
                value={draft.mediaPath}
                onChange={(event) => model.setMediaPath(event.target.value)}
              />
            </label>
          </div>
        )}

        <div className="video-overlays-row">
          <Button type="submit" disabledReason={addDisabledReason}>
            Add overlay
          </Button>
        </div>
      </form>

      <div
        className="video-overlays-section"
        aria-label="Overlay layout preview"
      >
        <h4 className="video-overlays-section-title">Layout preview</h4>
        <div className="video-overlays-row">
          <label className="video-overlays-field" htmlFor={layoutTimeInputId}>
            <span>Timestamp (s)</span>
            <input
              id={layoutTimeInputId}
              className="video-overlays-input"
              type="number"
              min="0"
              step="0.1"
              value={draft.layoutTSecText}
              onChange={(event) => model.setLayoutTSecText(event.target.value)}
            />
          </label>
          <label
            className="video-overlays-field"
            htmlFor={layoutAspectSelectId}
          >
            <span>Aspect</span>
            <select
              id={layoutAspectSelectId}
              className="video-overlays-input"
              value={draft.layoutAspect}
              onChange={(event) =>
                model.setLayoutAspect(event.target.value as OverlayCanvasAspect)
              }
            >
              {ASPECT_OPTIONS.map((option) => (
                <option key={option.id} value={option.id}>
                  {option.label}
                </option>
              ))}
            </select>
          </label>
          <Button
            disabledReason={layoutDisabledReason}
            onClick={() => void model.previewLayout()}
          >
            Preview layout
          </Button>
        </div>
        {model.lastLayout ? (
          <div className="video-overlays-section">
            <p className="video-overlays-meta" role="status">
              {`Layout at ${model.lastLayout.t_sec.toFixed(1)}s (${model.lastLayout.aspect}, ${model.lastLayout.width}x${model.lastLayout.height}): ${model.lastLayout.active_count} active layers`}
            </p>
            {model.lastLayout.items.length > 0 ? (
              <ul className="video-overlays-list">
                {model.lastLayout.items.map((item) => (
                  <li
                    key={`${item.overlay_id}-${item.row}-${item.z_index}`}
                    className="video-overlays-meta"
                  >
                    {`${item.overlay_id} (${kindLabel(item.kind)}, row ${item.row}): ${item.rect.width}x${item.rect.height} @ alpha ${item.alpha.toFixed(2)}`}
                  </li>
                ))}
              </ul>
            ) : null}
          </div>
        ) : null}
      </div>

      <InlineError message={model.error} />
    </section>
  );
}

function VideoOverlaysPanelHost({
  projectPath,
  onPreviewInMonitor,
  emptyFallback,
  isPhone,
}: VideoOverlaysPanelProps & {
  readonly projectPath: string;
}) {
  const viewportIsPhone = useViewportClass() === "phone";
  const project = useDaw((s) => s.project);
  const speakerOptions = useMemo(
    () => extractTrackSpeakerOptions(project?.tracks),
    [project?.tracks],
  );
  const model = useVideoOverlays({
    enabled: true,
    projectPath,
    isPhone: isPhone ?? viewportIsPhone,
  });
  if (!model.visible) {
    if (model.error) {
      return (
        <section className="video-overlays-panel" aria-label={SECTION_LABEL}>
          <InlineError message={model.error} />
          <div className="video-overlays-row">
            <Button
              disabledReason={
                model.loading ? "Refreshing overlays." : undefined
              }
              onClick={() => void model.refresh()}
            >
              Retry
            </Button>
          </div>
        </section>
      );
    }
    if (model.loading && emptyFallback) {
      return (
        <section className="video-overlays-panel" aria-label={SECTION_LABEL}>
          <p className="video-overlays-meta" role="status">
            Checking overlays…
          </p>
        </section>
      );
    }
    return emptyFallback ? <>{emptyFallback}</> : null;
  }
  return (
    <VideoOverlaysPanelView
      model={model}
      onPreviewInMonitor={onPreviewInMonitor}
      speakerOptions={speakerOptions}
      getPlayheadSec={() => useDawStore.getState().playheadSec}
    />
  );
}

/**
 * Host-only Video Overlays & Lower Thirds panel: renders nothing when video
 * is disabled, for guests, on Home, or when visible === false without `emptyFallback`.
 */
export function VideoOverlaysPanel({
  onPreviewInMonitor,
  emptyFallback,
  isPhone,
}: VideoOverlaysPanelProps = {}) {
  const hostPath = useHostVideoProjectPath();
  return hostPath !== null ? (
    <VideoOverlaysPanelHost
      projectPath={hostPath}
      onPreviewInMonitor={onPreviewInMonitor}
      emptyFallback={emptyFallback}
      isPhone={isPhone}
    />
  ) : null;
}
