import { type ReactNode, useEffect, useId, useMemo, useRef } from "react";
import type {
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
import { resolveOverlaySpeakerName } from "../video/monitorOverlays";
import {
  extractTrackSpeakerOptions,
  formatPlayheadRange,
  type LowerThirdTextDraft,
  overlayPreviewSeekSec,
  resolveOverlayRefLabel,
} from "../video/videoOverlaysDraft";
import { overlayKindLabel } from "../video/videoOverlaysModel";
import { ClipStartField } from "./ClipStartField";
import { LowerThirdTextFields } from "./LowerThirdTextFields";
import { OverlayFileCopyRow } from "./OverlayFileCopyRow";
import { OverlayFileField } from "./OverlayFileField";
import { useHostVideoProjectPath } from "./useHostVideoProjectPath";
import { VideoColorsField } from "./VideoColorsField";
import { VideoFontField } from "./VideoFontField";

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
    ...(overlay.subtitle ? [overlay.subtitle] : []),
    `${overlay.start_sec.toFixed(1)}s–${overlay.end_sec.toFixed(1)}s`,
    `z:${overlay.z}`,
  ];
  return parts.join(" · ");
}

function OverlayInlineEditForm({
  overlay,
  editDraft,
  nameInVideo,
  speakerOptions,
  isPhone,
  busy,
  editValidationError,
  onSetRef,
  onSetStartText,
  onSetEndText,
  onSetZText,
  onSetSourceStartText,
  onSetMediaPath,
  onSetText,
  onSave,
  onCancel,
}: {
  readonly overlay: OverlayEntryResponse;
  readonly editDraft: VideoOverlayEditDraft;
  readonly nameInVideo: (speakerRef: string) => string;
  readonly speakerOptions?: readonly VideoOverlaySpeakerOption[];
  readonly isPhone: boolean;
  readonly busy: boolean;
  readonly editValidationError: string | null;
  readonly onSetRef: (value: string) => void;
  readonly onSetStartText: (value: string) => void;
  readonly onSetEndText: (value: string) => void;
  readonly onSetZText: (value: string) => void;
  readonly onSetSourceStartText: (value: string) => void;
  readonly onSetMediaPath: (value: string) => void;
  readonly onSetText: (text: Partial<LowerThirdTextDraft>) => void;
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
        {overlay.kind === "lower_third" ? (
          <label className="video-overlays-field" htmlFor={refId}>
            <span>Speaker ID</span>
            <input
              id={refId}
              className="video-overlays-input"
              type="text"
              value={editDraft.ref}
              onChange={(event) => onSetRef(event.target.value)}
            />
          </label>
        ) : (
          <OverlayFileField
            kind={overlay.kind}
            value={editDraft.mediaPath}
            busy={busy}
            onType={onSetMediaPath}
            onChoose={(file) => onSetMediaPath(file.path)}
          />
        )}
        <label className="video-overlays-field" htmlFor={startId}>
          <span>Start (s)</span>
          <input
            id={startId}
            className="video-overlays-input"
            type="number"
            min="0"
            step="any"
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
            step="any"
            value={editDraft.endText}
            onChange={(event) => onSetEndText(event.target.value)}
          />
        </label>
        {overlay.kind === "broll" ? (
          <ClipStartField
            value={editDraft.sourceStartText}
            onChange={onSetSourceStartText}
          />
        ) : null}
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
      {overlay.kind === "lower_third" ? (
        <LowerThirdTextFields
          text={editDraft}
          speakerName={nameInVideo(editDraft.ref)}
          onChange={onSetText}
        />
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
  nameInVideo = String,
  getPlayheadSec,
}: {
  readonly model: VideoOverlaysModel;
  /** The name a lower third shows for this speaker or track. */
  readonly nameInVideo?: (speakerRef: string) => string;
  readonly onPreviewInMonitor?: (seekSec: number) => void;
  readonly speakerOptions?: readonly VideoOverlaySpeakerOption[];
  readonly getPlayheadSec?: () => number;
}) {
  const panel = useRef<HTMLElement>(null);
  const refInputId = useId();
  const startInputId = useId();
  const endInputId = useId();
  const zInputId = useId();
  const layoutTimeInputId = useId();
  const layoutAspectSelectId = useId();

  const { draft } = model;
  const isLowerThird = draft.kind === "lower_third";
  const addDisabledReason = model.busy
    ? BUSY_REASON
    : (model.addValidationError ?? undefined);
  const layoutDisabledReason = model.busy
    ? BUSY_REASON
    : (model.layoutValidationError ?? undefined);

  return (
    <section
      ref={panel}
      tabIndex={-1}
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

      <VideoFontField />
      <VideoColorsField />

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
                      {overlayKindLabel(overlay.kind)}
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
                    nameInVideo={nameInVideo}
                    speakerOptions={speakerOptions}
                    isPhone={model.isPhone}
                    busy={model.busy}
                    editValidationError={model.editValidationError}
                    onSetRef={model.setEditRef}
                    onSetStartText={model.setEditStartText}
                    onSetEndText={model.setEditEndText}
                    onSetZText={model.setEditZText}
                    onSetSourceStartText={model.setEditSourceStartText}
                    onSetMediaPath={model.setEditMediaPath}
                    onSetText={model.setEditText}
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
          {isLowerThird ? (
            <label className="video-overlays-field" htmlFor={refInputId}>
              <span>Speaker ID</span>
              <input
                id={refInputId}
                className="video-overlays-input"
                type="text"
                value={draft.ref}
                onChange={(event) => model.setRef(event.target.value)}
              />
            </label>
          ) : (
            <OverlayFileField
              value={draft.mediaPath}
              busy={model.busy}
              onType={model.setMediaPath}
              onChoose={model.chooseFile}
            />
          )}
          <label className="video-overlays-field" htmlFor={startInputId}>
            <span>Start (s)</span>
            <input
              id={startInputId}
              className="video-overlays-input"
              type="number"
              min="0"
              step="any"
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
              step="any"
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
                const range = formatPlayheadRange(getPlayheadSec());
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
                onClick={() => model.setRef(sp.id)}
              >
                {sp.label}
              </Button>
            ))}
          </div>
        ) : null}

        {isLowerThird ? (
          <LowerThirdTextFields
            text={draft}
            speakerName={nameInVideo(draft.ref)}
            onChange={model.setText}
          />
        ) : draft.kind === "broll" ? (
          <div className="video-overlays-row">
            <ClipStartField
              value={draft.sourceStartText}
              onChange={model.setSourceStartText}
            />
          </div>
        ) : null}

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
              step="any"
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
                    {`${item.overlay_id} (${overlayKindLabel(item.kind)}, row ${item.row}): ${item.rect.width}x${item.rect.height} @ alpha ${item.alpha.toFixed(2)}`}
                  </li>
                ))}
              </ul>
            ) : null}
          </div>
        ) : null}
      </div>

      <div className="video-overlays-row">
        {/* Always here, so that a screen reader hears it fill. */}
        <span className="video-overlays-meta" role="status">
          {model.copyId
            ? "Copying the file into the project. A large video can take a while."
            : null}
        </span>
        {model.copyId ? (
          <OverlayFileCopyRow
            key={model.copyId}
            copyId={model.copyId}
            onCancel={() => {
              model.cancelCopy();
              // The button goes away, and the keyboard's place with it.
              panel.current?.focus({ preventScroll: true });
            }}
          />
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
  const historyHead = project?.history?.head_id ?? null;
  const speakerOptions = useMemo(
    () => extractTrackSpeakerOptions(project?.tracks),
    [project?.tracks],
  );
  const model = useVideoOverlays({
    enabled: true,
    projectPath,
    historyHead,
    isPhone: isPhone ?? viewportIsPhone,
  });
  // The overlay selected on the timeline opens in its form.
  const selectedId = useDawStore((s) =>
    s.selection?.kind === "overlay" ? s.selection.id : null,
  );
  const listed = model.overlays.some(({ id }) => id === selectedId);
  const { startEditingOverlay } = model;
  const openedId = useRef<string | null>(null);
  useEffect(() => {
    if (selectedId === openedId.current || !(listed || selectedId === null)) {
      return;
    }
    openedId.current = selectedId;
    if (selectedId !== null) startEditingOverlay(selectedId);
  }, [listed, selectedId, startEditingOverlay]);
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
      nameInVideo={(ref) => resolveOverlaySpeakerName(project?.tracks, ref)}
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
