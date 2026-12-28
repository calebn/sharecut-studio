import { type ReactNode, useEffect, useMemo, useRef } from "react";
import type { OverlayEntryResponse, OverlayKindWire } from "../api";
import { useOverlayFocus } from "../hooks/useOverlayFocus";
import {
  useVideoOverlays,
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
import { BUSY_REASON, useDisabledReasonNote } from "../ui/disabledReason";
import type { PillTone } from "../ui/pillClassName";
import { resolveOverlaySpeakerName } from "../video/monitorOverlays";
import {
  formatPlayheadRange,
  overlayName,
  overlayPhrase,
  overlayPreviewSeekSec,
  overlaySpanText,
  peopleOf,
  type VideoOverlayPerson,
} from "../video/videoOverlaysDraft";
import { overlayKindLabel } from "../video/videoOverlaysModel";
import { OverlayFileCopyRow } from "./OverlayFileCopyRow";
import { useHostVideoProjectPath } from "./useHostVideoProjectPath";
import { VideoColorsField } from "./VideoColorsField";
import { VideoFontField } from "./VideoFontField";
import { VideoOverlayFields } from "./VideoOverlayFields";

const SECTION_LABEL = "Video overlays";

const KIND_OPTIONS: readonly {
  readonly id: OverlayKindWire;
  readonly label: string;
}[] = [
  { id: "lower_third", label: "Lower third" },
  { id: "broll", label: "B-Roll" },
  { id: "still", label: "Still" },
];

function kindTone(kind: OverlayKindWire): PillTone {
  if (kind === "lower_third") return "ok";
  if (kind === "broll") return "audition";
  return "neutral";
}

/**
 * `Ann · Host · 0:10 to 0:14`, with the row when it is not the one at the bottom, and whether
 * b-roll is heard.
 */
function overlaySummary(
  overlay: OverlayEntryResponse,
  people: readonly VideoOverlayPerson[],
): string {
  return [
    overlayName(overlay, people),
    ...(overlay.subtitle ? [overlay.subtitle] : []),
    overlaySpanText(overlay),
    ...(overlay.z > 0 ? [`Row ${overlay.z + 1}`] : []),
    ...(overlay.sound ? ["With sound"] : []),
    ...(overlay.sound_moved ? ["Sound moved by hand"] : []),
  ].join(" · ");
}

function OverlayInlineEditForm({
  overlay,
  model,
  people,
  nameInVideo,
}: {
  readonly overlay: OverlayEntryResponse;
  readonly model: VideoOverlaysModel;
  readonly people: readonly VideoOverlayPerson[];
  readonly nameInVideo: (speakerRef: string) => string;
}) {
  const { note, describedBy } = useDisabledReasonNote(
    model.editValidationError,
    "video-overlays-meta",
  );
  if (!model.editDraft) return null;
  return (
    <form
      className="video-overlays-edit-form"
      aria-label={`Edit ${overlayPhrase(overlay, people)}`}
      onSubmit={(event) => {
        event.preventDefault();
        void model.saveOverlayEdit();
      }}
    >
      <VideoOverlayFields
        kind={overlay.kind}
        fileKind={overlay.kind === "lower_third" ? undefined : overlay.kind}
        draft={model.editDraft}
        people={people}
        nameInVideo={nameInVideo}
        isPhone={model.isPhone}
        busy={model.busy}
        onRef={model.setEditRef}
        onStart={model.setEditStartText}
        onEnd={model.setEditEndText}
        onRow={model.setEditRowText}
        onClipStart={model.setEditSourceStartText}
        onTypeFile={model.setEditMediaPath}
        onChooseFile={model.chooseEditFile}
        onText={model.setEditText}
        onWhole={model.setEditWhole}
        onSound={model.setEditSound}
      />
      {model.isPhone && overlay.z > 0 ? (
        <p className="video-overlays-meta">
          On a phone, overlays share one row. Save moves this one to row 1, at
          the bottom.
        </p>
      ) : null}
      <div className="video-overlays-actions">
        <Button
          type="submit"
          disabledReason={
            model.busy ? BUSY_REASON : (model.editValidationError ?? undefined)
          }
          {...describedBy}
        >
          Save
        </Button>
        <Button type="button" onClick={() => model.cancelEditingOverlay()}>
          Cancel
        </Button>
      </div>
      {note}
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
  people = [],
  nameInVideo = String,
  getPlayheadSec,
}: {
  readonly model: VideoOverlaysModel;
  /** The name a lower third shows for this speaker or track. */
  readonly nameInVideo?: (speakerRef: string) => string;
  readonly onPreviewInMonitor?: (seekSec: number) => void;
  readonly people?: readonly VideoOverlayPerson[];
  readonly getPlayheadSec?: () => number;
}) {
  const panel = useRef<HTMLElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const addHeading = useRef<HTMLHeadingElement>(null);
  const focus = useOverlayFocus(model, heading, addHeading);
  const { draft } = model;
  const { note: addNote, describedBy: addDescribedBy } = useDisabledReasonNote(
    model.addValidationError,
    "video-overlays-meta",
  );

  return (
    <section
      ref={panel}
      tabIndex={-1}
      className="video-overlays-panel"
      aria-label={SECTION_LABEL}
      aria-busy={model.busy || model.loading || undefined}
      onClickCapture={focus.onClickCapture}
    >
      <div className="video-overlays-header">
        <div className="video-overlays-row">
          <h3 ref={heading} tabIndex={-1} className="video-overlays-title">
            {SECTION_LABEL}
          </h3>
          <Pill>{`${model.overlays.length} total`}</Pill>
          {model.isPhone ? <Pill>Single row</Pill> : null}
        </div>
        <Button
          disabledReason={
            model.busy
              ? BUSY_REASON
              : model.loading
                ? "Refreshing overlays."
                : undefined
          }
          onClick={() => void model.refresh()}
        >
          Refresh overlays
        </Button>
      </div>

      <VideoFontField />
      <VideoColorsField />

      {model.overlays.length > 0 ? (
        <ul className="video-overlays-list" aria-label="Overlays">
          {model.overlays.map((overlay) => {
            const isEditing =
              model.editingOverlayId === overlay.id && model.editDraft !== null;
            const phrase = overlayPhrase(overlay, people);
            return (
              <li key={overlay.id} className="video-overlays-card">
                <div className="video-overlays-card-header">
                  <div className="video-overlays-row">
                    <Pill tone={kindTone(overlay.kind)}>
                      {overlayKindLabel(overlay.kind)}
                    </Pill>
                    <span className="video-overlays-meta">
                      {overlaySummary(overlay, people)}
                    </span>
                  </div>
                  <div className="video-overlays-actions">
                    {onPreviewInMonitor ? (
                      <Button
                        aria-label={`Preview ${phrase}`}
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
                      ref={focus.editButton(overlay.id)}
                      aria-label={`Edit ${phrase}`}
                      aria-expanded={isEditing}
                      disabledReason={model.busy ? BUSY_REASON : undefined}
                      onClick={() => model.startEditingOverlay(overlay.id)}
                    >
                      Edit
                    </Button>
                    <Button
                      aria-label={`Remove ${phrase}`}
                      disabledReason={model.busy ? BUSY_REASON : undefined}
                      onClick={() => {
                        focus.removing(overlay.id);
                        void model.removeOverlay(overlay.id);
                      }}
                    >
                      Remove
                    </Button>
                  </div>
                </div>
                {isEditing ? (
                  <OverlayInlineEditForm
                    overlay={overlay}
                    model={model}
                    people={people}
                    nameInVideo={nameInVideo}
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
          focus.adding();
          void model.addOverlay();
        }}
      >
        <h4
          ref={addHeading}
          tabIndex={-1}
          className="video-overlays-section-title"
        >
          Add overlay
        </h4>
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

        <VideoOverlayFields
          kind={draft.kind}
          draft={draft}
          people={people}
          nameInVideo={nameInVideo}
          isPhone={model.isPhone}
          busy={model.busy}
          onRef={model.setRef}
          onStart={model.setStartText}
          onEnd={model.setEndText}
          onRow={model.setRowText}
          onClipStart={model.setSourceStartText}
          onTypeFile={model.setMediaPath}
          onChooseFile={model.chooseFile}
          onText={model.setText}
          onWhole={model.setWhole}
          onSound={model.setSound}
        >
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
        </VideoOverlayFields>

        <div className="video-overlays-row">
          <Button
            type="submit"
            disabledReason={
              model.busy ? BUSY_REASON : (model.addValidationError ?? undefined)
            }
            {...addDescribedBy}
          >
            Add overlay
          </Button>
        </div>
        {addNote}
      </form>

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
  const people = useMemo(() => peopleOf(project?.tracks), [project?.tracks]);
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
      people={people}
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
