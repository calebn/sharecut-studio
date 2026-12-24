import { createHostRecordRoom } from "../../api";
import {
  createdRoomNotes,
  roomWithLiveKeys,
  type useHostRoomReader,
} from "../../record";
import { errorMessage } from "../../utils/apiError";
import {
  deliverRecordInviteUrl,
  type LinkDeliveryCallbacks,
} from "./shareLinkDelivery";
import {
  ABANDONED,
  copyWhenMade,
  RECORD_LINES,
  type Scope,
  visitReporter,
} from "./shareVisit";

type HostRoomReader = ReturnType<ReturnType<typeof useHostRoomReader>>;
type AnnounceAfterVisit = Parameters<typeof visitReporter>[0];

export async function performCreateRecord({
  scope,
  turn,
  holdCreate,
  isCurrent,
  isStillOwned,
  readHostRoom,
  announceAfterVisit,
  callbacks,
  load,
  setError,
  withVideo,
}: {
  scope: Scope;
  turn: number;
  holdCreate: (path: string) => Promise<void>;
  isCurrent: () => boolean;
  isStillOwned: () => boolean;
  readHostRoom: () => HostRoomReader | null;
  announceAfterVisit: AnnounceAfterVisit;
  callbacks: LinkDeliveryCallbacks;
  load: (scope: Scope) => Promise<void>;
  setError: React.Dispatch<React.SetStateAction<string | null>>;
  withVideo?: boolean;
}): Promise<void> {
  const report = visitReporter(
    announceAfterVisit,
    scope,
    turn,
    false,
    RECORD_LINES,
  );
  const made = (async () => {
    await holdCreate(scope.projectPath);
    if (!isCurrent() || !isStillOwned()) throw ABANDONED;
    const room =
      withVideo === true
        ? createHostRecordRoom(scope.projectPath, undefined, {
            withVideo: true,
          })
        : createHostRecordRoom(scope.projectPath);
    return roomWithLiveKeys(await room);
  })();
  const copying = copyWhenMade(made, isCurrent, (room) => room.guest.url);
  try {
    const room = await made;
    readHostRoom()?.recheck();
    const carry = { notes: createdRoomNotes(room) };
    if (!isCurrent()) {
      report.notCopied(carry);
      return;
    }
    await deliverRecordInviteUrl({
      scope,
      turn,
      token: room.guest.token,
      url: room.guest.url,
      copiedLine: RECORD_LINES.copied,
      plainLine: RECORD_LINES.plain,
      refusedMessage: `Your browser would not copy the guest link. Use Copy guest link, or copy it by hand: ${room.guest.url}`,
      copying,
      report,
      carry,
      callbacks,
    });
    await load(scope);
    if (carry.notes.length > 0 && isCurrent()) {
      setError((now) => [now, ...carry.notes].filter(Boolean).join(" "));
    }
  } catch (err) {
    if (isCurrent()) setError(errorMessage(err));
    else if (err !== ABANDONED) report.failed(err);
  }
}
