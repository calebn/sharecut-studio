import { createHostRecordRoom } from "../../api";
import { createdRoomNotes, type useHostRoomReader } from "../../record";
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
  type visitReporter,
} from "./shareVisit";

type HostRoomReader = ReturnType<ReturnType<typeof useHostRoomReader>>;
type VisitReporter = ReturnType<typeof visitReporter>;

export async function performCreateRecord({
  scope,
  turn,
  holdCreate,
  isCurrent,
  isStillOwned,
  readHostRoom,
  report,
  callbacks,
  load,
  setError,
}: {
  scope: Scope;
  turn: number;
  holdCreate: (path: string) => Promise<void>;
  isCurrent: () => boolean;
  isStillOwned: () => boolean;
  readHostRoom: () => HostRoomReader | null;
  report: VisitReporter;
  callbacks: LinkDeliveryCallbacks;
  load: (scope: Scope) => Promise<void>;
  setError: React.Dispatch<React.SetStateAction<string | null>>;
}): Promise<void> {
  const made = (async () => {
    await holdCreate(scope.projectPath);
    if (!isCurrent() || !isStillOwned()) throw ABANDONED;
    return createHostRecordRoom(scope.projectPath);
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
