import { copyText } from "../../record";
import {
  type ShareCopiedKey,
  type ShareCopyKind,
  shareCopyKey,
} from "../../stages/deliver/shareLogic";
import type { HostShareRow } from "../../types/shares";
import { shareUrlWithSheet } from "../../utils/shareUrl";
import {
  type Carry,
  type CreateRequest,
  type Scope,
  type visitReporter,
} from "./shareVisit";

/** Callbacks `shareLinkDelivery` uses to report copy/share outcomes back to `ShareFlowProvider`. */
export type LinkDeliveryCallbacks = {
  isCurrent: (scope: Scope) => boolean;
  isCurrentTurn: (turn: number) => boolean;
  clearTurnCopied: (turn: number) => void;
  markCopied: (key: ShareCopiedKey) => void;
  markBlocked: (key: ShareCopiedKey, label: string, message: string) => void;
  refuseCopy: (turn: number) => boolean;
  announce: (message: string) => void;
  currentRows: () => readonly HostShareRow[];
  setError: (message: string) => void;
};

/** Delivers a freshly minted share link via the system share sheet (when requested) or clipboard copy. */
export async function deliverCreatedLink({
  request,
  share,
  turn,
  name,
  lines,
  carry,
  copying,
  report,
  reportSharedAfterVisit,
  callbacks,
}: {
  request: CreateRequest;
  share: HostShareRow;
  turn: number;
  name: string;
  lines: { readonly copied: string; readonly plain: string };
  carry: Carry;
  copying: Promise<void> | null;
  report: ReturnType<typeof visitReporter>;
  reportSharedAfterVisit: () => void;
  callbacks: LinkDeliveryCallbacks;
}): Promise<void> {
  if (!share.url) {
    callbacks.announce(lines.plain);
    return;
  }
  if (!request.viaShare) {
    try {
      await copying;
      if (!callbacks.isCurrent(request.scope)) {
        report.copied(carry);
        return;
      }
      if (!callbacks.isCurrentTurn(turn)) {
        callbacks.announce(lines.plain);
        return;
      }
      callbacks.markCopied(shareCopyKey("link", share.token));
      callbacks.announce(lines.copied);
    } catch {
      if (!callbacks.isCurrent(request.scope)) {
        report.notCopied(carry);
        return;
      }
      if (callbacks.refuseCopy(turn)) {
        callbacks.markBlocked(
          shareCopyKey("link", share.token),
          name,
          `${name} created. Your browser would not copy it, so it is selected: copy it with the keyboard.`,
        );
      } else {
        callbacks.announce(lines.plain);
      }
    }
    return;
  }
  if (!callbacks.isCurrentTurn(turn)) {
    callbacks.announce(lines.plain);
    return;
  }
  const shared = await shareUrlWithSheet(share.url);
  if (!callbacks.isCurrent(request.scope)) {
    if (shared === "shared" && callbacks.isCurrentTurn(turn)) {
      reportSharedAfterVisit();
    } else {
      report.notCopied(carry);
    }
    return;
  }
  if (!callbacks.isCurrentTurn(turn)) {
    callbacks.announce(lines.plain);
    return;
  }
  if (shared === "shared") {
    callbacks.clearTurnCopied(turn);
    callbacks.announce(`${name} shared`);
    return;
  }
  if (shared === "cancelled") {
    callbacks.clearTurnCopied(turn);
    callbacks.announce("Link ready. Not shared yet.");
    return;
  }
  try {
    await copyText(share.url);
    if (!callbacks.isCurrent(request.scope)) {
      report.copied(carry);
      return;
    }
    if (!callbacks.isCurrentTurn(turn)) {
      callbacks.announce(lines.plain);
      return;
    }
    callbacks.markCopied(shareCopyKey("link", share.token));
    callbacks.announce(lines.copied);
  } catch {
    if (!callbacks.isCurrent(request.scope)) {
      report.notCopied(carry);
      return;
    }
    if (callbacks.refuseCopy(turn)) {
      callbacks.markBlocked(
        shareCopyKey("link", share.token),
        name,
        "Link ready. Select it to copy.",
      );
    } else {
      callbacks.announce(lines.plain);
    }
  }
}

/** Copies `text` to the clipboard or transitions the row/error UI if the browser refuses. */
export async function copyShareValueWithFallback({
  scope,
  turn,
  kind,
  token,
  label,
  text,
  blockedRowMessage,
  callbacks,
}: {
  scope: Scope;
  turn: number;
  kind: ShareCopyKind;
  token: string;
  label: string;
  text: string;
  blockedRowMessage: string;
  callbacks: LinkDeliveryCallbacks;
}): Promise<void> {
  try {
    await copyText(text);
    if (!callbacks.isCurrent(scope) || !callbacks.isCurrentTurn(turn)) return;
    callbacks.markCopied(shareCopyKey(kind, token));
    callbacks.announce(`${label} copied`);
  } catch {
    if (!callbacks.isCurrent(scope)) return;
    if (callbacks.refuseCopy(turn)) {
      const key = shareCopyKey(kind, token);
      const onRow = callbacks
        .currentRows()
        .some((row) => row.token === token && row.kind !== "record");
      if (kind === "link" && onRow) {
        callbacks.markBlocked(key, label, blockedRowMessage);
      } else {
        callbacks.setError(
          `Your browser would not copy the ${label.toLowerCase()}. Copy it by hand: ${text}`,
        );
      }
    }
  }
}

/** Invokes the phone system share sheet for an existing link, falling back to clipboard copy. */
export async function deliverListedShareUrl({
  scope,
  turn,
  kind,
  token,
  label,
  text,
  callbacks,
}: {
  scope: Scope;
  turn: number;
  kind: ShareCopyKind;
  token: string;
  label: string;
  text: string;
  callbacks: LinkDeliveryCallbacks;
}): Promise<void> {
  const result = await shareUrlWithSheet(text);
  if (!callbacks.isCurrent(scope) || !callbacks.isCurrentTurn(turn)) return;
  if (result === "shared") {
    callbacks.clearTurnCopied(turn);
    callbacks.announce(`${label} shared`);
    return;
  }
  if (result === "cancelled") {
    callbacks.clearTurnCopied(turn);
    callbacks.announce("Link ready. Not shared yet.");
    return;
  }
  await copyShareValueWithFallback({
    scope,
    turn,
    kind,
    token,
    label,
    text,
    blockedRowMessage: "Link ready. Select it to copy.",
    callbacks,
  });
}

/** Copies a newly minted or replaced record invite URL, or sets an inline hand-copy error if refused. */
export async function deliverRecordInviteUrl({
  scope,
  turn,
  token,
  url,
  copiedLine,
  plainLine,
  refusedMessage,
  copying,
  report,
  carry,
  callbacks,
}: {
  scope: Scope;
  turn: number;
  token: string;
  url: string | null;
  copiedLine: string;
  plainLine: string;
  refusedMessage: string;
  copying: Promise<void>;
  report: ReturnType<typeof visitReporter>;
  carry?: Carry;
  callbacks: Pick<
    LinkDeliveryCallbacks,
    "isCurrent" | "markCopied" | "refuseCopy" | "announce" | "setError"
  >;
}): Promise<void> {
  if (!url) {
    callbacks.announce(plainLine);
    return;
  }
  try {
    await copying;
    if (!callbacks.isCurrent(scope)) {
      report.copied(carry);
      return;
    }
    callbacks.markCopied(shareCopyKey("link", token));
    callbacks.announce(copiedLine);
  } catch {
    if (!callbacks.isCurrent(scope)) {
      report.notCopied(carry);
      return;
    }
    callbacks.announce(plainLine);
    if (callbacks.refuseCopy(turn)) {
      callbacks.setError(refusedMessage);
    }
  }
}
