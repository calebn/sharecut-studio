import { useId, useState } from "react";
import { useModels } from "../../../models";
import {
  earlierRoomEndable,
  liveRoomHold,
  useRecordHostStore,
} from "../../../record";
import {
  formatWhen,
  type RecordRoomGroup,
  ROOM_LINK_COPY,
  roomCreatedAt,
  type ShareOptions,
  shareCopyKey,
  shareRowsOf,
} from "../../../stages/deliver/shareLogic";
import { ONLINE_SHARING_GUIDE_URL } from "../../../stages/deliver/tunnelStatusCopy";
import type { HostShareRow } from "../../../types/shares";
import { Button, EmptyState, Pill } from "../../../ui";
import { BUSY_REASON, useDisabledReasonNote } from "../../../ui/disabledReason";
import {
  ASSISTANT_LINK_MARK,
  copyReasonOf,
  localOnlyNoteOf,
  roomIsLocalOnly,
  rowIsLocalOnly,
} from "./inviteLogic";
import { ShareQrDialog } from "./ShareQrDialog";

type EndProps = {
  options: ShareOptions;
  /** Ends an earlier room at once; the toast the flow raises carries the Undo. */
  onEndRoom: (sessionId: string) => void;
};

function roomHasVideo(room: RecordRoomGroup): boolean {
  return [...room.guests, ...room.producers].some(
    (row) => row.capabilities?.includes("video") === true,
  );
}

/** The record rooms of the project, each with its guest and producer links, an End room for an earlier room, and Create record links. */
export function RecordLinks({
  labelledBy,
  ...props
}: EndProps & { labelledBy: string }) {
  const { options } = props;
  const videoEnabled = useModels().video;
  const [withVideo, setWithVideo] = useState(false);
  const { rooms } = shareRowsOf(options.rows);
  const held = useRecordHostStore((s) =>
    s.snapshot
      ? liveRoomHold({
          snapshot: s.snapshot,
          endedSessionId: s.endedSessionId,
        })
      : null,
  );
  const heldNote = useDisabledReasonNote(held, "inv-note inv-held-note", true);
  const createBlockedReason = held ?? copyReasonOf(options) ?? undefined;
  return (
    <>
      {rooms.length === 0 ? (
        <EmptyState>
          {options.listFailed
            ? "Could not list your rooms."
            : options.loaded
              ? "No record rooms yet."
              : "Looking for your rooms…"}
        </EmptyState>
      ) : (
        <ul className="inv-list" aria-labelledby={labelledBy}>
          {rooms.map((room) => (
            <RoomCard
              key={room.sessionId}
              room={room}
              rooms={rooms}
              videoEnabled={videoEnabled}
              {...props}
            />
          ))}
        </ul>
      )}
      <div className="inv-actions">
        <Button
          disabledReason={createBlockedReason}
          {...heldNote.describedBy}
          onClick={() => {
            if (videoEnabled && withVideo) {
              options.onCreateRecord({ withVideo: true });
            } else {
              options.onCreateRecord();
            }
          }}
        >
          Create record links
        </Button>
        {videoEnabled ? (
          <label className="inv-video-toggle">
            <input
              type="checkbox"
              checked={withVideo}
              disabled={Boolean(createBlockedReason)}
              onChange={(event) => setWithVideo(event.currentTarget.checked)}
            />
            <span>Record video</span>
          </label>
        ) : null}
        {rooms.length > 0 && options.onOpenRecord ? (
          <Button
            disabledReason={options.busy ? BUSY_REASON : undefined}
            onClick={options.onOpenRecord}
          >
            Open Record stage
          </Button>
        ) : null}
      </div>
      {heldNote.note}
    </>
  );
}

function RoomCard({
  room,
  rooms,
  videoEnabled,
  options,
  onEndRoom,
}: EndProps & {
  room: RecordRoomGroup;
  rooms: readonly RecordRoomGroup[];
  videoEnabled: boolean;
}) {
  const { busy } = options;
  const labelId = useId();
  const noteId = useId();
  const showVideoBadge = videoEnabled && roomHasVideo(room);
  const localOnly =
    !options.tunnelPending && roomIsLocalOnly(room, options.tunnel);
  const endable = useRecordHostStore((s) =>
    earlierRoomEndable(
      s.snapshot,
      room.sessionId,
      rooms.map((r) => ({
        sessionId: r.sessionId,
        createdAt: roomCreatedAt(r),
      })),
    ),
  );
  const created = roomCreatedAt(room);
  const busyNote = useDisabledReasonNote(busy ? BUSY_REASON : null, "inv-note");
  return (
    <li className="inv-item inv-room">
      <div className="inv-room-main">
        <div className="inv-room-heading">
          <span id={labelId} className="inv-room-title">
            Record room
          </span>
          {showVideoBadge ? <Pill>Video</Pill> : null}
        </div>
        {created ? (
          <span className="inv-note">Created {formatWhen(created)}</span>
        ) : null}
      </div>
      {(room.guests.length === 0 ? [null] : room.guests).map((guest, index) => (
        <RoomLink
          key={guest?.token ?? `guest-missing-${index}`}
          options={options}
          link={guest}
          linkRole="guest"
          noteId={localOnly ? noteId : undefined}
          fallbackKey={room.sessionId}
        />
      ))}
      {(room.producers.length === 0 ? [null] : room.producers).map(
        (producer, index) => (
          <RoomLink
            key={producer?.token ?? `producer-missing-${index}`}
            options={options}
            link={producer}
            linkRole="producer"
            noteId={localOnly ? noteId : undefined}
            fallbackKey={`${room.sessionId}-producer`}
          />
        ),
      )}
      {localOnly ? (
        <p id={noteId} className="inv-note">
          {localOnlyNoteOf(options.tunnel)} Turn on online sharing to invite
          anyone.{" "}
          <a
            className="inv-guide"
            href={ONLINE_SHARING_GUIDE_URL}
            target="_blank"
            rel="noreferrer"
          >
            How to turn on online sharing{" "}
            <span className="sr-only">(opens in a new tab)</span>
          </a>
        </p>
      ) : null}
      {endable ? (
        <div className="inv-actions">
          <Button
            variant="danger"
            className="inv-danger"
            disabledReason={busy ? BUSY_REASON : undefined}
            aria-label={
              created ? `End room created ${formatWhen(created)}` : "End room"
            }
            {...busyNote.describedBy}
            onClick={() => onEndRoom(room.sessionId)}
          >
            End room
          </Button>
          {busyNote.note}
        </div>
      ) : null}
    </li>
  );
}

function RoomLink({
  options,
  link,
  linkRole,
  fallbackKey,
  noteId,
}: {
  options: ShareOptions;
  link: HostShareRow | null;
  linkRole: keyof typeof ROOM_LINK_COPY;
  fallbackKey: string;
  noteId?: string;
}) {
  const { busy, copiedKey, onCopy, onLoadQr, onReplaceInvite } = options;
  const [qrOpen, setQrOpen] = useState(false);
  const labelId = useId();
  const copy = ROOM_LINK_COPY[linkRole];
  const key = shareCopyKey("link", link?.token ?? fallbackKey);
  const busyReason = busy ? BUSY_REASON : undefined;
  const copyReason =
    busyReason ??
    (link?.invite_closed
      ? "This invite is closed. Replace it to share a new link."
      : !link?.url
        ? "This link has no address to copy yet."
        : undefined);
  const qrReason =
    busyReason ??
    (link?.invite_closed
      ? "This invite is closed. Replace it to scan a new link."
      : !link?.url
        ? "This link has no address to scan yet."
        : undefined);
  return (
    <div className="inv-room-link">
      <div className="inv-room-main">
        <span id={labelId} className="inv-room-title">
          {link?.invite_closed ? copy.closed : copy.title}
        </span>
        {link?.minted_by ? (
          <span className="inv-note">{ASSISTANT_LINK_MARK}</span>
        ) : null}
        <span className="inv-address sys-mono">
          {link ? link.token : "Missing. Create new record links."}
        </span>
      </div>
      <div className="inv-actions">
        <Button
          disabledReason={copyReason}
          aria-describedby={
            noteId && link && rowIsLocalOnly(link, options.tunnel)
              ? `${labelId} ${noteId}`
              : labelId
          }
          onClick={() =>
            onCopy(
              "link",
              link?.token ?? fallbackKey,
              copy.copyLabel,
              link?.url ?? null,
            )
          }
        >
          {copiedKey === key ? copy.copied : copy.copy}
        </Button>
        {onLoadQr && link && !link.invite_closed ? (
          <Button
            disabledReason={qrReason}
            aria-label={`Show QR code for ${copy.title}`}
            onClick={() => setQrOpen(true)}
          >
            Show QR code
          </Button>
        ) : null}
        {link?.invite_closed ? (
          <Button
            disabledReason={busyReason}
            onClick={() => onReplaceInvite(link.token)}
          >
            {copy.replace}
          </Button>
        ) : null}
      </div>
      {onLoadQr && link && !link.invite_closed ? (
        <ShareQrDialog
          open={qrOpen}
          onClose={() => setQrOpen(false)}
          token={link.token}
          roleLabel={linkRole === "producer" ? "Producer" : "Guest"}
          fallbackUrl={null}
          onLoadQr={onLoadQr}
          onCopy={(url) => onCopy("link", link.token, copy.copyLabel, url)}
        />
      ) : null}
    </div>
  );
}
