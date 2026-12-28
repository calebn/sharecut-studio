import { type ReactNode, useId } from "react";
import type {
  OverlayFileChoice,
  OverlayKindWire,
  OverlayMediaKind,
} from "../api";
import { SegmentedControl, ToggleButton } from "../ui";
import {
  type LowerThirdTextDraft,
  NOT_IN_EPISODE,
  personOf,
  showsWhole,
  type VideoOverlayEditDraft,
  type VideoOverlayPerson,
} from "../video/videoOverlaysDraft";
import { LowerThirdTextFields } from "./LowerThirdTextFields";
import { OverlayFileField } from "./OverlayFileField";

function Field({
  label,
  value,
  describedBy,
  onChange,
}: {
  readonly label: string;
  readonly value: string;
  readonly describedBy?: string;
  readonly onChange: (value: string) => void;
}) {
  const id = useId();
  return (
    <label className="video-overlays-field" htmlFor={id}>
      <span>{label}</span>
      <input
        id={id}
        className="video-overlays-input"
        type="text"
        autoComplete="off"
        value={value}
        aria-describedby={describedBy}
        onChange={(event) => onChange(event.target.value)}
      />
    </label>
  );
}

function PersonField({
  value,
  people,
  onChoose,
}: {
  readonly value: string;
  readonly people: readonly VideoOverlayPerson[];
  readonly onChoose: (ref: string) => void;
}) {
  const id = useId();
  const chosen = personOf(value, people)?.id ?? value;
  const known = people.some((person) => person.id === chosen);
  return (
    <label className="video-overlays-field" htmlFor={id}>
      <span>Person</span>
      <select
        id={id}
        className="video-overlays-input"
        value={chosen}
        onChange={(event) => onChoose(event.target.value)}
      >
        <option value="">
          {people.length > 0 ? "Choose a person" : "No people yet"}
        </option>
        {people.map((person) => (
          <option key={person.id} value={person.id}>
            {person.label}
          </option>
        ))}
        {chosen === "" || known ? null : (
          <option value={chosen}>{NOT_IN_EPISODE}</option>
        )}
      </select>
    </label>
  );
}

const PICTURE_FITS = [
  { whole: false, label: "Fill the frame" },
  { whole: true, label: "Show all of it" },
] as const;

/** Whether b-roll or a still is cropped to the frame or shows whole. */
function PictureFitField({
  kind,
  whole,
  onChoose,
}: {
  readonly kind: OverlayKindWire;
  readonly whole: boolean;
  readonly onChoose: (whole: boolean) => void;
}) {
  return (
    <div className="video-overlays-row">
      <SegmentedControl label="Picture in the frame" role="radiogroup">
        {PICTURE_FITS.map((fit) => (
          <ToggleButton
            key={fit.label}
            quiet
            role="radio"
            aria-checked={whole === fit.whole}
            pressed={whole === fit.whole}
            onClick={() => onChoose(fit.whole)}
          >
            {fit.label}
          </ToggleButton>
        ))}
      </SegmentedControl>
      <span className="video-overlays-meta">
        {whole
          ? "Where its shape differs from the frame, the room beside it is black."
          : "Where its shape differs from the frame, its edges are cut off."}
        {whole && kind === "still"
          ? " A see-through logo keeps the show in sight around it."
          : null}
      </span>
    </div>
  );
}

/** Who or what an overlay shows, when and on which row, in the add form and in the edit form. */
export function VideoOverlayFields({
  kind,
  fileKind,
  draft,
  people,
  nameInVideo,
  isPhone,
  busy,
  onRef,
  onStart,
  onEnd,
  onRow,
  onClipStart,
  onTypeFile,
  onChooseFile,
  onText,
  onWhole,
  children,
}: {
  readonly kind: OverlayKindWire;
  /** The kind the file has to be. Without one the file decides. */
  readonly fileKind?: OverlayMediaKind;
  readonly draft: VideoOverlayEditDraft;
  readonly people: readonly VideoOverlayPerson[];
  /** The name a lower third shows for this speaker or track. */
  readonly nameInVideo: (speakerRef: string) => string;
  readonly isPhone: boolean;
  readonly busy: boolean;
  readonly onRef: (ref: string) => void;
  readonly onStart: (text: string) => void;
  readonly onEnd: (text: string) => void;
  readonly onRow: (text: string) => void;
  readonly onClipStart: (text: string) => void;
  readonly onTypeFile: (path: string) => void;
  readonly onChooseFile: (file: OverlayFileChoice) => void;
  readonly onText: (text: Partial<LowerThirdTextDraft>) => void;
  readonly onWhole: (whole: boolean) => void;
  /** At the end of the row with the times. */
  readonly children?: ReactNode;
}) {
  const rowNoteId = useId();
  return (
    <>
      <div className="video-overlays-row">
        {kind === "lower_third" ? (
          <PersonField value={draft.ref} people={people} onChoose={onRef} />
        ) : (
          <OverlayFileField
            kind={fileKind}
            value={draft.mediaPath}
            busy={busy}
            onType={onTypeFile}
            onChoose={onChooseFile}
          />
        )}
        <Field label="Start" value={draft.startText} onChange={onStart} />
        <Field label="End" value={draft.endText} onChange={onEnd} />
        {kind === "broll" ? (
          <Field
            label="Start in clip"
            value={draft.sourceStartText}
            onChange={onClipStart}
          />
        ) : null}
        {isPhone ? null : (
          <Field
            label="Row"
            value={draft.rowText}
            describedBy={rowNoteId}
            onChange={onRow}
          />
        )}
        {children}
      </div>
      {isPhone ? null : (
        <p id={rowNoteId} className="video-overlays-meta">
          Row 1 is at the bottom. A higher row covers the ones under it.
        </p>
      )}
      {kind === "lower_third" ? (
        <LowerThirdTextFields
          text={draft}
          speakerName={draft.ref === "" ? "" : nameInVideo(draft.ref)}
          onChange={onText}
        />
      ) : (
        <PictureFitField
          kind={kind}
          whole={showsWhole(kind, draft.whole)}
          onChoose={onWhole}
        />
      )}
    </>
  );
}
