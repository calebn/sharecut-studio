import { useId } from "react";
import type { LowerThirdAlignWire } from "../api";
import {
  LOWER_THIRD_TEXT_MAX,
  type LowerThirdTextDraft,
} from "../video/videoOverlaysDraft";

const ALIGNMENT_OPTIONS: readonly {
  readonly id: LowerThirdAlignWire;
  readonly label: string;
}[] = [
  { id: "left", label: "Left" },
  { id: "center", label: "Center" },
  { id: "right", label: "Right" },
];

/** What a lower third says and where it stands, in the add form and in the edit form. */
export function LowerThirdTextFields({
  text,
  speakerName,
  onChange,
}: {
  readonly text: LowerThirdTextDraft;
  /** Shown while the name is empty. */
  readonly speakerName: string;
  readonly onChange: (text: Partial<LowerThirdTextDraft>) => void;
}) {
  const id = useId();
  return (
    <div className="video-overlays-row">
      <label
        className="video-overlays-field video-overlays-field--wide"
        htmlFor={`${id}-name`}
      >
        <span>Name</span>
        <input
          id={`${id}-name`}
          className="video-overlays-input"
          type="text"
          maxLength={LOWER_THIRD_TEXT_MAX}
          placeholder={speakerName}
          value={text.name}
          onChange={(event) => onChange({ name: event.target.value })}
        />
      </label>
      <label
        className="video-overlays-field video-overlays-field--wide"
        htmlFor={`${id}-subtitle`}
      >
        <span>Line under the name</span>
        <input
          id={`${id}-subtitle`}
          className="video-overlays-input"
          type="text"
          maxLength={LOWER_THIRD_TEXT_MAX}
          placeholder="Host, guest or job title"
          value={text.subtitle}
          onChange={(event) => onChange({ subtitle: event.target.value })}
        />
      </label>
      <label className="video-overlays-field" htmlFor={`${id}-side`}>
        <span>Alignment</span>
        <select
          id={`${id}-side`}
          className="video-overlays-input"
          value={text.alignment}
          onChange={(event) =>
            onChange({ alignment: event.target.value as LowerThirdAlignWire })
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
  );
}
