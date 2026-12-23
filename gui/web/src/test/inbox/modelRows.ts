/** What the model holds every row on screen to. */

import { expect } from "vitest";
import type { AttemptStore } from "../../record/inbox/attemptStore";
import { endsAttempt } from "../../record/inbox/policy";
import {
  COPY_WAITING_HOST,
  COPY_WITHDRAWN,
  HINT_UNREACHABLE,
  HINT_WILL_RETRY,
} from "../../record/inbox/receipt";
import type { Attempt } from "../../record/inbox/records";
import { pastUploading } from "../../record/inbox/reduce";
import { finalRefusal } from "../../record/inbox/renewal";
import { ROOM_TONE_TAKE_INDEX } from "../../record/inbox/wire";
import { keeperWavPath, roomToneWavPath } from "../../record/keeper/store";
import { GUESTS, guestKey, takeKey } from "./modelPorts";
import type { createRig } from "./rig";

export type Client = ReturnType<ReturnType<typeof createRig>["client"]>;

export type Seen = {
  r: ReturnType<typeof createRig>;
  truth: AttemptStore;
  locks: boolean;
  channel: boolean;
  live: () => { guest: number; inbox: Client }[];
  /** Every attempt ever stored, as a tab may still show one that is pruned. */
  madeFor: ReadonlyMap<string, string>;
  landed: ReadonlySet<string>;
  locked: ReadonlySet<string>;
  resolved: ReadonlyMap<string, number>;
  asked: ReadonlySet<string>;
  withdrawnAtBroker: ReadonlySet<string>;
};

/**
 * A row never reads paused on the publish where its bytes rose, unless the
 * broker has refused it since: a part lands and the next call is turned down.
 */
export function watchBytes(
  inbox: Client,
  refusals: ReadonlyMap<string, number>,
  violations: string[],
): void {
  /* Refusals counted when the bytes last changed or the row last read paused. */
  const sent = new Map<string, { bytes: number; refusals: number }>();
  inbox.subscribe(() => {
    const { items, blocked, leader } = inbox.getSnapshot();
    if (blocked || !leader) return;
    for (const { attemptId, receipt, withdrawPending } of items) {
      if (!attemptId) continue;
      const before = sent.get(attemptId);
      const rose = before !== undefined && receipt.bytesStaged > before.bytes;
      const counted = refusals.get(attemptId) ?? 0;
      /* Parts in flight may still land after the broker has gone quiet. */
      const stalled =
        receipt.phase === "paused" && receipt.hint !== HINT_UNREACHABLE;
      if (rose && stalled && !withdrawPending && counted === before.refusals) {
        violations.push(`paused while sending: ${receipt.hint}`);
      }
      const moved = before?.bytes !== receipt.bytesStaged;
      sent.set(attemptId, {
        bytes: receipt.bytesStaged,
        refusals: moved || stalled ? counted : before.refusals,
      });
    }
  });
}

export function pathOf(guest: number, take: number, segment: number): string {
  const who = GUESTS[guest] as (typeof GUESTS)[number];
  return take === ROOM_TONE_TAKE_INDEX
    ? roomToneWavPath(who.sessionId, who.participantId)
    : keeperWavPath({ ...who, takeIndex: take, segmentIndex: segment });
}

export async function checkRows(
  seen: Seen,
  attempts: Attempt[],
): Promise<void> {
  const { r, truth, live, madeFor, landed, locked, resolved, asked } = seen;
  const byHash = new Map(attempts.map((a) => [a.headerHash, a]));
  for (const { guest, inbox } of live()) {
    const snapshot = inbox.getSnapshot();
    if (!seen.channel && !snapshot.leader) continue;
    const status = await truth.status(guestKey(guest));
    const inForce = (await truth.links())
      .filter((link) => link.key.startsWith(`${guestKey(guest)}/`))
      .sort((a, b) => (b.accepted?.atMs ?? -1) - (a.accepted?.atMs ?? -1))[0];
    for (const row of snapshot.items) {
      const attempt = byHash.get(row.attemptId ?? "");
      if (row.receipt.phase === "saved") {
        const hash = row.attemptId ?? "";
        expect(r.broker.view(hash)?.kind, "Saved, unproven").toBe("saved");
        expect(landed.has(madeFor.get(hash) ?? ""), "not landed").toBe(true);
      }
      if (r.flags.hostReachable) {
        expect(row.receipt.text, "host reachable").not.toBe(COPY_WAITING_HOST);
        expect(row.receipt.offersRetry, "host reachable").toBe(false);
      }
      if (row.receipt.hint === HINT_UNREACHABLE && attempt) {
        /* An old link's expiry does not stop the newer link from going on. */
        const own = attempt.frozen.linkKey === inForce?.key;
        const next = own ? attempt.last?.next : undefined;
        expect(
          next?.kind === "refused" && next.reason === "expired",
          "says an upload continues that was refused",
        ).toBe(false);
      }
      /* A blocked tab shows what it last read, which may be behind, and with
       * no lock and no channel another tab of this guest stores unheard. */
      const behind =
        !seen.locks &&
        !seen.channel &&
        live().filter((c) => c.guest === guest).length > 1;
      const goesOn =
        row.receipt.hint === HINT_UNREACHABLE ||
        (row.receipt.phase === "uploading" && !snapshot.blocked);
      const open = attempt && !pastUploading(attempt.last?.state ?? null);
      if (goesOn && !behind && attempt && open) {
        const next = attempt.last?.next;
        /* A newer link can lift what an old link's answer says, not these. */
        const lifts =
          attempt.frozen.linkKey !== inForce?.key &&
          !(next?.kind === "refused" && finalRefusal(next));
        expect(
          attempt.ended !== null || (!lifts && endsAttempt(next)),
          "says an upload goes on that has been ended",
        ).toBe(false);
      }
      const path = pathOf(guest, row.takeIndex, row.segmentIndex);
      const unsure = snapshot.blocked || row.receipt.hint === HINT_WILL_RETRY;
      if (!row.attemptId && !unsure && !locked.has(path)) {
        expect(r.sink.files.has(path), `row for no file: ${path}`).toBe(true);
      }
      if (row.receipt.text === COPY_WITHDRAWN) {
        const key = takeKey(guestKey(guest), row.takeIndex);
        expect(resolved.has(key) || asked.has(key), "Withdrawn unasked").toBe(
          true,
        );
        if (!row.attemptId) continue;
        expect(seen.withdrawnAtBroker.has(key), "Withdrawn unasked").toBe(true);
        const held = r.broker.view(row.attemptId ?? "")?.kind;
        /* A later Saved proof replaces it at the next poll. */
        expect(
          ["uploading", "staged", "picked_up", "needs_review"],
          "Withdrawn while held",
        ).not.toContain(held);
      }
      if (!row.receipt.offersRetry || snapshot.blocked) continue;
      const kind = attempt?.last?.state?.kind;
      expect(["staged", "picked_up", "needs_review"]).not.toContain(kind);
      /* An ended header keeps its last state, and only a new one can go on. */
      if (kind === "uploading") {
        expect(attempt?.ended, "Send again on a live upload").not.toBeNull();
      }
      const alone = live().filter((c) => c.guest === guest).length === 1;
      if (snapshot.leader && (seen.locks || alone)) {
        expect(status?.silentSince ?? null, "retry while silent").toBeNull();
      }
    }
  }
}
