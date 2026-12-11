import type { ReactNode, RefObject } from "react";
import {
  GUEST_SCRIPT_LABEL,
  type ScriptGuest,
} from "../stage/edit/script/scriptGuest";
import { percentOf } from "./progress";
import { StatusRow } from "./StatusRow";
import { SystemIcon } from "./SystemIcon";
import type { ScriptStatus } from "./scriptPieces";

export interface ScriptPaneHeaderProps {
  wrapChrome: boolean;
  captionOnly: boolean;
  guest?: ScriptGuest;
  guestLabelId: string;
  showHeader: boolean;
  phoneGuest: boolean;
  headerAction?: ReactNode;
  headerActionRef: RefObject<HTMLDivElement | null>;
  onFind?: () => void;
  attachFind: (node: HTMLButtonElement | null) => void;
  unsureShown: number;
  onNextUnsure?: () => void;
  onShowCutTextChange?: (next: boolean) => void;
  showCutText: boolean;
  onFollowChange?: (next: boolean) => void;
  following: boolean;
  captureReadingPosition: () => void;
  status: ScriptStatus;
  findBar?: ReactNode;
}

export function ScriptPaneHeader({
  wrapChrome,
  captionOnly,
  guest,
  guestLabelId,
  showHeader,
  phoneGuest,
  headerAction,
  headerActionRef,
  onFind,
  attachFind,
  unsureShown,
  onNextUnsure,
  onShowCutTextChange,
  showCutText,
  onFollowChange,
  following,
  captureReadingPosition,
  status,
  findBar,
}: ScriptPaneHeaderProps) {
  const content = (
    <>
      {captionOnly && guest ? (
        <p id={guestLabelId} className="sys-script-caption">
          {GUEST_SCRIPT_LABEL[guest]}
        </p>
      ) : null}
      {showHeader ? (
        <div className="sys-script-header">
          {headerAction != null ? (
            <div ref={headerActionRef} className="sys-script-tools">
              {headerAction}
            </div>
          ) : null}
          <div className="sys-script-tools">
            {onFind ? (
              <button
                ref={attachFind}
                type="button"
                className="sys-script-tool"
                aria-label="Find in transcript"
                onClick={onFind}
              >
                <SystemIcon name="text-search" size={16} />
              </button>
            ) : null}
            {unsureShown > 0 && onNextUnsure ? (
              <button
                type="button"
                className="sys-script-tool sys-script-unsure"
                aria-label={`${unsureShown} unsure ${unsureShown === 1 ? "word" : "words"}, go to the next`}
                onClick={onNextUnsure}
              >
                <span aria-hidden="true">? {unsureShown}</span>
              </button>
            ) : null}
            {onShowCutTextChange ? (
              <button
                type="button"
                className="sys-script-tool"
                aria-label="Show cut text"
                aria-pressed={showCutText}
                onClick={() => onShowCutTextChange(!showCutText)}
              >
                <SystemIcon name={showCutText ? "eye" : "eye-off"} size={16} />
              </button>
            ) : null}
            {onFollowChange ? (
              <button
                type="button"
                className="sys-script-tool"
                aria-label="Follow the playhead"
                aria-pressed={following}
                onClick={() => {
                  if (following) captureReadingPosition();
                  onFollowChange(!following);
                }}
              >
                <SystemIcon name="pin" size={16} />
              </button>
            ) : null}
          </div>
          {guest && !phoneGuest ? (
            <span id={guestLabelId} className="sys-script-guest">
              {GUEST_SCRIPT_LABEL[guest]}
            </span>
          ) : null}
          <div className="sys-script-notice" data-kind={status.kind}>
            {status.kind === "transcribing" ? (
              <StatusRow
                density="inline"
                state="running"
                title="Transcribing"
                detail={
                  status.progress === undefined
                    ? undefined
                    : `${percentOf(status.progress)}%`
                }
                valueText={
                  status.progress === undefined
                    ? undefined
                    : `${percentOf(status.progress)} percent`
                }
                progress={status.progress}
              />
            ) : null}
            {status.kind === "outOfDate" ? (
              <StatusRow
                density="inline"
                state="needs-you"
                title="Transcript out of date"
                action={{
                  label: "Update",
                  name: "Update transcript",
                  onAction: status.onUpdate,
                }}
              />
            ) : null}
          </div>
        </div>
      ) : null}
      {findBar}
    </>
  );

  if (wrapChrome) {
    return <div className="sys-script-chrome">{content}</div>;
  }
  return content;
}
