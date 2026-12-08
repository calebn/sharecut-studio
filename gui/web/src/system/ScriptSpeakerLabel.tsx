import type { KeyboardEvent } from "react";
import { SPACE_PLAYS } from "../keymap/typing";
import { PersonAvatar } from "./Person";
import {
  firstName,
  type ScriptTurn,
  speakerButtonLabel,
  TRACK_MUTED_NOTE,
} from "./scriptPieces";

type SpeakerActions = {
  registerMargin: (
    turnId: string,
    control: "speaker",
    el: HTMLElement | null,
  ) => void;
  marginKey: (
    event: KeyboardEvent<HTMLElement>,
    turnId: string,
    control: "speaker",
  ) => void;
  speaker: (turnId: string, anchor: HTMLElement) => void;
};

export function SpeakerLabel({
  turn,
  interactive,
  actions,
}: {
  turn: ScriptTurn;
  interactive: boolean;
  actions: SpeakerActions;
}) {
  const content = (
    <>
      <PersonAvatar person={turn.speaker} size={20} drawn={interactive} />
      <span className="sys-script-name">{firstName(turn.speaker.name)}</span>
    </>
  );
  return (
    <>
      {interactive ? (
        <button
          type="button"
          className="sys-script-speaker"
          tabIndex={-1}
          data-margin="speaker"
          {...SPACE_PLAYS}
          aria-label={speakerButtonLabel(turn)}
          ref={(el) => actions.registerMargin(turn.id, "speaker", el)}
          onKeyDown={(event) => actions.marginKey(event, turn.id, "speaker")}
          onClick={(event) => actions.speaker(turn.id, event.currentTarget)}
        >
          {content}
        </button>
      ) : (
        <span className="sys-script-speaker">{content}</span>
      )}
      {turn.trackMuted ? (
        <span className="sys-script-track-muted" aria-hidden="true">
          {TRACK_MUTED_NOTE}
        </span>
      ) : null}
    </>
  );
}
