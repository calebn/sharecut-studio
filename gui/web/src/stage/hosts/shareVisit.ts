import {
  type MutableRefObject,
  useCallback,
  useLayoutEffect,
  useRef,
} from "react";
import type { HostRevoked } from "../../api";
import {
  assertCreateAllowed,
  freshHostRows,
  type useHostRoomReader,
} from "../../record";
import {
  createRecoveryOf,
  type ShareChoices,
  type ShareLinkWarning,
} from "../../stages/deliver/shareLogic";
import { useDawStore } from "../../state/dawStore";
import { ApiError, errorMessage } from "../../utils/apiError";
import { toastCopy } from "../../utils/toastCatalog";
import { copyWhenReady } from "./copyWhenReady";

/** The project and visit a result belongs to. */
export type Scope = {
  projectPath: string;
  projectEpoch: number;
  generation: number;
};

export type CreateRequest = {
  scope: Scope;
  choices: ShareChoices;
  /** The listen link, made from the Deliver row or the sheet's Listen group. */
  listen: boolean;
  /** Attempt the OS share sheet after minting, falling back to clipboard copy. */
  viaShare?: boolean;
};
export type Owner = { scope: Scope; kind: "visit" | "end" | "create-review" };
export type Ending =
  | { kind: "link"; token: string }
  | { kind: "room"; sessionId: string };

export function isRoomGone(err: unknown): boolean {
  return err instanceof ApiError && err.status === 404;
}

export const NO_ADDRESS = new Error("The link has no address to copy yet.");
export const ABANDONED = new Error(
  "The project or stage changed before the link arrived.",
);

/** Where the links are on show: the Deliver stage's listen link, or the Invite sheet over any stage. */
export function sharesShown(s: {
  stage: string;
  openSheet: string | null;
}): boolean {
  return s.stage === "deliver" || s.openSheet === "invite";
}

export function inviteSheetShown(s: {
  openSheet: string | null;
  composer: { surface: string };
}): boolean {
  return s.openSheet === "invite" && s.composer.surface !== "chapters";
}

/** What a link is called in the status line. */
export function linkNameOf(request: CreateRequest): string {
  return request.listen ? "Listen link" : "Review link";
}

type ToastId = Parameters<
  ReturnType<typeof useDawStore.getState>["dismissFeedbackToast"]
>[0];

/** Ends the sentence with a period unless it already has closing punctuation. */
export function sentence(s: string): string {
  return /[.!?]$/.test(s) ? s : `${s}.`;
}

/** The status lines for a finished link, by whether the copy landed. */
export function visitLines(
  name: string,
  verb: string,
  copied = "and copied",
  notDone = toastCopy("share.linkNotDone", name, verb),
) {
  return {
    plain: toastCopy("share.linkPlain", name, verb),
    copied: toastCopy("share.linkDone", name, verb, copied),
    notCopied: toastCopy("share.linkNotCopied", name, verb),
    notDone,
  };
}
export type VisitLines = ReturnType<typeof visitLines>;

export const RECORD_LINES = visitLines(
  "Record links",
  "created",
  "and guest link copied",
  toastCopy("share.recordLinksNotCreated"),
);

/** Why a link was not made, as the Invite sheet would say it. */
export function createDetailOf(err: unknown): string {
  const recover = createRecoveryOf(err);
  return recover.kind === "refresh" || recover.kind === "stale_master"
    ? recover.message
    : errorMessage(err);
}

/** What a toast cannot hold, carried into the next visit that shows the links. */
export type Carry = {
  warning?: ShareLinkWarning | null;
  notes?: string[];
  recovery?: { request: CreateRequest; message: string };
};

export type AfterOpts = {
  tone?: "error";
  /** The copy this flow began; a later copy start supersedes it. */
  turn: number;
  listen: boolean;
  copied: boolean;
  /** The line without a claim about the clipboard. */
  plain: string;
  carry?: Carry;
};
export type AnnounceAfterVisit = (
  scope: Scope,
  message: string,
  opts: AfterOpts,
) => void;

/** One flow's way to report how its link ended, once its visit is over. */
export function visitReporter(
  announce: AnnounceAfterVisit,
  scope: Scope,
  turn: number,
  listen: boolean,
  lines: VisitLines,
) {
  const base = { turn, listen, plain: lines.plain };
  return {
    copied: (carry?: Carry) =>
      announce(scope, lines.copied, { ...base, copied: true, carry }),
    notCopied: (carry?: Carry) =>
      announce(scope, lines.notCopied, { ...base, copied: false, carry }),
    failed: (err: unknown, carry?: Carry) =>
      announce(
        scope,
        toastCopy(
          "share.notDoneDetail",
          lines.notDone,
          sentence(createDetailOf(err)),
        ),
        {
          ...base,
          tone: "error",
          copied: false,
          carry,
        },
      ),
  };
}

/** Starts the copy with the mint, and takes the link when it arrives; rejects if the visit ended first. */
export function copyWhenMade<T>(
  made: Promise<T>,
  visitIsOn: () => boolean,
  urlOf: (made: T) => string | null,
): Promise<void> {
  const copying = copyWhenReady(
    made.then((value) => {
      if (!visitIsOn()) throw ABANDONED;
      const url = urlOf(value);
      if (!url) throw NO_ADDRESS;
      return url;
    }),
  );
  copying.catch(() => undefined);
  return copying;
}

const hasNote = (carry?: Carry) =>
  Boolean(carry?.warning || carry?.notes?.length);
const hasCarry = (carry?: Carry) => hasNote(carry) || Boolean(carry?.recovery);

/**
 * Tells the person how a link finished after the visit that asked for it ended;
 * the visit's own status line is gone. Offers Open Invite unless the links are on
 * show. What a toast cannot hold goes to the visit on show now, or the next one.
 */
export function useAnnounceAfterVisit(h: {
  isSameProject: (scope: Scope) => boolean;
  relist: (scope: Scope) => void;
  latestStart: MutableRefObject<number>;
  apply: (carry: Carry) => void;
  idle: () => boolean;
}): { announceAfterVisit: AnnounceAfterVisit; takeCarry: () => Carry | null } {
  const { isSameProject, relist, latestStart, apply, idle } = h;
  const announceStatus = useDawStore((s) => s.announceStatus);
  const project = useDawStore((s) => `${s.projectPath}\0${s.projectEpoch}`);
  const seen = useRef(project);
  const toastId = useRef<ToastId | null>(null);
  const pending = useRef<Carry | null>(null);

  useLayoutEffect(() => {
    if (seen.current === project) return;
    seen.current = project;
    if (toastId.current !== null) {
      useDawStore.getState().dismissFeedbackToast(toastId.current);
    }
    toastId.current = null;
    pending.current = null;
  }, [project]);

  const takeCarry = useCallback(() => {
    const carry = pending.current;
    pending.current = null;
    return carry;
  }, []);

  const announceAfterVisit = useCallback<AnnounceAfterVisit>(
    (scope, message, opts) => {
      if (!isSameProject(scope)) return;
      relist(scope);
      const s = useDawStore.getState();
      const shown = inviteSheetShown(s);
      const superseded = opts.turn !== latestStart.current;
      const failed = opts.tone === "error";
      const { carry } = opts;
      if (carry && hasCarry(carry)) {
        if (sharesShown(s) && idle()) apply(carry);
        else pending.current = carry;
      }
      if (superseded && shown) {
        if (failed) {
          announceStatus(toastCopy("share.earlierFailed", message), {
            tone: "error",
          });
          toastId.current = useDawStore.getState().feedbackToast?.id ?? null;
        }
        return;
      }
      const listenOnDeliver = opts.listen && s.stage === "deliver";
      const reopen = !shown && !listenOnDeliver;
      const copied = opts.copied && !superseded;
      let line = superseded && !failed ? opts.plain : message;
      if (hasNote(carry) && !shown) {
        line = `${sentence(line)} ${toastCopy("share.noteSuffix", listenOnDeliver)}`;
      }
      announceStatus(line, {
        tone: opts.tone,
        action:
          reopen && (!copied || hasCarry(carry))
            ? {
                label: toastCopy("share.openInvite"),
                run: () => {
                  if (isSameProject(scope)) useDawStore.getState().openInvite();
                },
              }
            : undefined,
      });
      toastId.current = useDawStore.getState().feedbackToast?.id ?? null;
    },
    [announceStatus, apply, idle, isSameProject, latestStart, relist],
  );
  return { announceAfterVisit, takeCarry };
}

export const OTHER_ROOM_ONLY =
  "Invite ends an earlier room. End the current room with End room in the Record header.";
export const NOTHING_TO_UNDO: HostRevoked = {
  restorableUntil: null,
  restoreMs: null,
  notRestorable: 0,
};

/** Waits for the host's own recording to land, and refuses a room that is not ready for links. */
export async function holdCreateFor(
  projectPath: string,
  readHostRoom: ReturnType<typeof useHostRoomReader>,
) {
  const { rows, slow } = await freshHostRows(readHostRoom);
  const room = readHostRoom();
  await assertCreateAllowed(
    projectPath,
    room
      ? {
          rows,
          rowsSlow: slow,
          hostKeeper: {
            settled: room.captureSettled ?? true,
            error: room.capture?.keeperError ?? null,
            ran: room.keeperRanTake ?? false,
          },
        }
      : null,
  );
}
