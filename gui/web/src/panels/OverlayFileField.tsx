import { useId } from "react";
import {
  type OverlayFileChoice,
  type OverlayMediaKind,
  pickOverlayFile,
} from "../api";
import { HostPickButton } from "./HostPickButton";

/**
 * The picture or video of an overlay, in the add form and in the edit form: chosen in
 * the computer's own file window, or typed on a device without one.
 */
export function OverlayFileField({
  kind,
  value,
  busy,
  onType,
  onChoose,
}: {
  /** The kind it has to be. Without one the file decides. */
  readonly kind?: OverlayMediaKind;
  readonly value: string;
  readonly busy: boolean;
  readonly onType: (path: string) => void;
  readonly onChoose: (file: OverlayFileChoice) => void;
}) {
  const id = useId();
  return (
    <>
      <label
        className="video-overlays-field video-overlays-field--wide"
        htmlFor={id}
      >
        <span>File</span>
        <input
          id={id}
          className="video-overlays-input"
          type="text"
          readOnly={busy}
          value={value}
          onChange={(event) => onType(event.target.value)}
        />
      </label>
      <HostPickButton
        label="Choose file"
        busy={busy}
        ask={() => pickOverlayFile(kind)}
        onPicked={onChoose}
      />
    </>
  );
}
