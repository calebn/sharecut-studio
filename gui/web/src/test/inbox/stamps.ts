/** The counter that orders broker calls and replies, for tests of the rules. */

import type { Snapshot } from "../../record/inbox/broker";
import type { Stamp } from "../../record/inbox/order";
import type { LinkRecord } from "../../record/inbox/records";
import { linkReplied } from "../../record/inbox/reduce";

let now = 0;
export const tick = (): number => ++now;

/** A call sent once every reply before it was in. */
export const inTurn = (): Stamp => ({ sent: tick(), heard: tick() });

/** The link once a status, asked after all before it, has said this. */
export function linkAfter(link: LinkRecord, snapshot: Snapshot): LinkRecord {
  return linkReplied(link, {
    type: "reply",
    reply: { kind: "ok", snapshot },
    call: "status",
    linkSecret: link.linkSecret,
    atMs: 0,
    ...inTurn(),
  });
}
