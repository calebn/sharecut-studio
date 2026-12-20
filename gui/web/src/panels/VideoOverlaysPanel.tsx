import { useId } from "react";
import type {
  LowerThirdAlignWire,
  OverlayCanvasAspect,
  OverlayEntryResponse,
  OverlayKindWire,
} from "../api";
import {
  useVideoOverlays,
  type VideoOverlaysModel,
} from "../hooks/useVideoOverlays";
import { useModels } from "../models";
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

function overlaySummary(overlay: OverlayEntryResponse): string {
  const parts = [
    overlay.ref,
    `${overlay.start_sec.toFixed(1)}s–${overlay.end_sec.toFixed(1)}s`,
    `z:${overlay.z}`,
  ];
  if (overlay.media_path) {
    parts.push(overlay.media_path);
  }
  return parts.join(" · ");
}

export function VideoOverlaysPanelView({
  model,
}: {
  readonly model: VideoOverlaysModel;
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
          {model.overlays.map((overlay) => (
            <li key={overlay.id} className="video-overlays-card">
              <div className="video-overlays-row">
                <Pill tone={kindTone(overlay.kind)}>
                  {kindLabel(overlay.kind)}
                </Pill>
                <span className="video-overlays-meta">
                  {overlaySummary(overlay)}
                </span>
              </div>
              <Button
                aria-label={`Remove overlay ${overlay.id}`}
                disabledReason={model.busy ? BUSY_REASON : undefined}
                onClick={() => void model.removeOverlay(overlay.id)}
              >
                Remove
              </Button>
            </li>
          ))}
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
        </div>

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
}: {
  readonly projectPath: string;
}) {
  const model = useVideoOverlays({
    enabled: true,
    projectPath,
  });
  if (!model.visible) {
    if (!model.error) return null;
    return (
      <section className="video-overlays-panel" aria-label={SECTION_LABEL}>
        <InlineError message={model.error} />
        <div className="video-overlays-row">
          <Button
            disabledReason={model.loading ? "Refreshing overlays." : undefined}
            onClick={() => void model.refresh()}
          >
            Retry
          </Button>
        </div>
      </section>
    );
  }
  return <VideoOverlaysPanelView model={model} />;
}

/**
 * Host-only Video Overlays & Lower Thirds panel: renders nothing when video
 * is disabled, for guests, on Home, or when visible === false.
 */
export function VideoOverlaysPanel() {
  const video = useModels().video;
  const guestMode = useDaw((s) => s.guestMode);
  const project = useDaw((s) => s.project);
  const projectPath = useDaw((s) => s.projectPath);
  return video &&
    guestMode === null &&
    project !== null &&
    projectPath !== "" ? (
    <VideoOverlaysPanelHost projectPath={projectPath} />
  ) : null;
}
