import { type KeyboardEvent, useId, useRef } from "react";
import { type LiveVideo, liveVideo, useRecordHostStore } from "../../record";

import { Sheet } from "../../system/Sheet";
import { StatusGlyph } from "../../system/StatusGlyph";
import { SystemIcon } from "../../system/SystemIcon";
import { Button } from "../../ui";

/**
 * Scrolls the open panel from its toggle. WebKit does not put a scroller with
 * nothing focusable in it into the Tab order, so no other key reaches it.
 */
function scrollFromToggle(event: KeyboardEvent, panel: HTMLElement | null) {
  if (!panel || panel.scrollHeight <= panel.clientHeight) return;
  if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
  const page = panel.clientHeight;
  const top = {
    ArrowDown: panel.scrollTop + page / 4,
    ArrowUp: panel.scrollTop - page / 4,
    PageDown: panel.scrollTop + page,
    PageUp: panel.scrollTop - page,
    Home: 0,
    End: panel.scrollHeight,
  }[event.key];
  if (top === undefined) return;
  event.preventDefault();
  event.stopPropagation();
  panel.scrollTop = top;
}

/** The people and notes behind the strip, in the inline panel or the sheet. */
function CameraVideoDetails({ people, roomNeeded }: LiveVideo) {
  return (
    <>
      {people.length > 0 ? (
        <ul className="stage-host-list">
          {people.map((person) => (
            <li
              key={person.id}
              className="stage-host-note stage-host-participant"
            >
              <span>{person.shownName}</span>
              {person.lines.map((line) => (
                <p
                  key={line}
                  className="stage-host-note stage-host-participant-detail"
                >
                  {line}
                </p>
              ))}
            </li>
          ))}
        </ul>
      ) : null}
      <p className="stage-host-note">
        Video is saved on this computer during the take or after, and joins the
        timeline after you stop. Video a device hasn't started to send isn't
        counted.
      </p>
      {roomNeeded ? (
        <p className="stage-host-note">
          Video still to send needs the room open.
        </p>
      ) : null}
    </>
  );
}

export type LiveRoomVideoProps = {
  sessionId: string;
  videoEnabled: boolean;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Phone: the details open as a bottom sheet over the room, above its dock. */
  sheet?: boolean;
};

/**
 * Camera video in the open room: one line, and the people behind a
 * disclosure that only the host opens. It is not a live region.
 */
export function LiveRoomVideo({
  sessionId,
  videoEnabled,
  open,
  onOpenChange,
  sheet = false,
}: LiveRoomVideoProps) {
  const session = useRecordHostStore(
    (s) =>
      s.recoverySessions.find((one) => one.session_id === sessionId) ?? null,
  );
  const panelId = useId();
  const panel = useRef<HTMLDivElement>(null);
  const start = useRef<HTMLDivElement>(null);
  if (!videoEnabled || session?.video_status === "off") return null;
  const video = liveVideo(session);
  const { headline, attention } = video;
  return (
    <div className="stage-host-record-video">
      <Button
        className="stage-host-record-video-toggle"
        aria-expanded={open}
        aria-haspopup={sheet ? "dialog" : undefined}
        aria-controls={open && !sheet ? panelId : undefined}
        onClick={(event) => {
          // The sheet rests on the room's dock, so bring the room into view.
          if (sheet && !open) {
            const host = event.currentTarget.closest(".stage-host");
            if (host) host.scrollTop = 0;
          }
          onOpenChange(!open);
        }}
        onKeyDown={(event) => scrollFromToggle(event, panel.current)}
      >
        <span className="stage-host-record-video-label">
          <span className="stage-host-record-video-title">Camera video</span>
          {/* A phone's row is shared with Comments: the sheet says the rest. */}
          <span
            className={
              sheet
                ? "stage-host-record-video-line sr-only"
                : "stage-host-record-video-line"
            }
          >
            {attention && !sheet ? (
              <StatusGlyph state="needs-you" dot text={false} />
            ) : null}
            <span>{headline}</span>
          </span>
          {sheet && attention ? (
            <StatusGlyph state="needs-you" dot text={false} />
          ) : null}
        </span>
        <SystemIcon name="chevron-down" />
      </Button>
      {sheet ? (
        // A sheet, because a panel under the room took the Room dock's height.
        <Sheet
          form="bottom"
          detent="fit"
          title="Camera video"
          open={open}
          onClose={() => onOpenChange(false)}
          panelClassName="sys-room-docked sys-room-video"
          initialFocusRef={start}
        >
          {/* Focus starts in the scroller, so the arrow keys scroll it in every browser. */}
          <div
            ref={start}
            tabIndex={-1}
            className="stage-host-record-video-body"
          >
            {video.people.length === 0 ? (
              <p className="stage-host-note">{headline}</p>
            ) : null}
            <CameraVideoDetails {...video} />
          </div>
        </Sheet>
      ) : open ? (
        <div ref={panel} id={panelId} className="stage-host-record-video-panel">
          <CameraVideoDetails {...video} />
        </div>
      ) : null}
    </div>
  );
}
