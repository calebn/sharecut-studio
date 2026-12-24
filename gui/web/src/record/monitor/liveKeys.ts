import { epochNow, type HostRoomKeys } from "../e2ee/hostRoomKeys";
import {
  RoomKeyGuest,
  RoomKeyHost,
  type RoomKeySink,
  type Schedule,
} from "../e2ee/roomKeys";
import {
  type ExchangeKeys,
  generateExchangeKeys,
  linkAuthKey,
} from "../e2ee/roomKeyWrap";
import {
  type CantHearReason,
  type RecordE2ee,
  subscribeRecordE2ee,
} from "./e2eeBus";

/**
 * Runs the live room's key exchange beside the media server connection
 * (#6557): the host's `RoomKeyHost`, or a person's `RoomKeyGuest`, fed by the
 * record socket's `E2ee` messages. A person says hello every few seconds until
 * a key arrives (a full queue can drop one), then every five, so a host that
 * reloaded, or that counted a dropped connection as a leave and moved to a new
 * key, seals the current key for them again within seconds.
 */

export type LiveE2eeSetup =
  | {
      readonly role: "host";
      readonly roomId: string;
      readonly keys: HostRoomKeys;
    }
  | {
      readonly role: "person";
      readonly roomId: string;
      readonly hostFingerprint: string;
      readonly linkSecret: Uint8Array;
    };

/** Sends an `E2ee` command; `false` when the socket is down. */
export type SendE2ee = (
  payload: Record<string, unknown>,
) => boolean | undefined;

export const HELLO_RETRY_MS = 2_500;
export const HELLO_KEEPALIVE_MS = 5_000;
export const HOST_ID = "p_host";

export type LiveKeys = {
  /** Who is in the room now; the host starts a new key when someone has gone. */
  syncPeers(ids: readonly string[]): void;
  hello(): void;
  stop(): void;
};

export type LiveKeysDeps = {
  setup: LiveE2eeSetup;
  localId: string;
  sink: RoomKeySink;
  send: SendE2ee;
  onError: (err: unknown) => void;
  /**
   * The host only: whether a person's link has this room's keys, as each
   * hello is checked. `false` is theirs alone (an old link, or one copied in
   * another browser); they can record but can't hear the room.
   */
  onLinkKeys?: (participantId: string, ok: boolean) => void;
  /**
   * The host only: a person says their page can't hear the room, and why
   * (`cant`, sent again every few seconds while it can't). Unchecked: the
   * relay could forge one, which only makes the host show a warning naming
   * them; it opens nothing and holds no key back.
   */
  onCantHear?: (participantId: string, reason: CantHearReason) => void;
  schedule?: Schedule;
  /** Test seam: the clock the host's first epoch starts from. */
  nowMs?: () => number;
};

const realSchedule: Schedule = (fn, ms) => {
  const id = setTimeout(fn, ms);
  return () => clearTimeout(id);
};

/** The newest epoch each room's host reached in this page, so a rebuilt connection goes above it. */
const lastEpochs = new Map<string, number>();
/** A person's exchange key per room and seat, kept across rebuilt connections, so a seal sealed for the last one still opens; another room's is wiped. */
const exchangeKeys = new Map<string, Promise<ExchangeKeys>>();

/**
 * Drops, and wipes, the exchange keys of every other room and seat: only the
 * one this page now sits in may need them again (its ML-KEM secret key sits
 * in page memory).
 */
function forgetOtherSeats(seat: string): void {
  for (const [other, keys] of exchangeKeys) {
    if (other === seat) continue;
    exchangeKeys.delete(other);
    void keys.then(
      (held) => held.kemSecret.fill(0),
      () => undefined,
    );
  }
}

export function startLiveKeys(deps: LiveKeysDeps): LiveKeys {
  let stopped = false;
  // Nothing is reported once stopped: a late seal or a failed derivation is no news then.
  const report = (err: unknown): void => {
    if (!stopped) deps.onError(err);
  };
  const linkKeys = (participantId: string, ok: boolean): void => {
    if (!stopped) deps.onLinkKeys?.(participantId, ok);
  };
  const cantHear = (participantId: string, reason: CantHearReason): void => {
    if (!stopped) deps.onCantHear?.(participantId, reason);
  };
  const keys =
    deps.setup.role === "host"
      ? hostKeys(deps, deps.setup, report, linkKeys, cantHear)
      : personKeys(deps, deps.setup, report);
  return {
    syncPeers: (ids) => keys.syncPeers(ids),
    hello: () => keys.hello(),
    stop: () => {
      stopped = true;
      keys.stop();
    },
  };
}

function hostKeys(
  deps: LiveKeysDeps,
  setup: Extract<LiveE2eeSetup, { role: "host" }>,
  report: (err: unknown) => void,
  linkKeys: (participantId: string, ok: boolean) => void,
  cantHear: (participantId: string, reason: CantHearReason) => void,
): LiveKeys {
  let stopped = false;
  const firstEpoch = Math.max(
    epochNow(deps.nowMs?.()),
    (lastEpochs.get(setup.roomId) ?? 0) + 1,
  );
  const ready: Promise<RoomKeyHost | null> = linkAuthKey(
    setup.keys.linkSecret,
  ).then(
    (authKey) => {
      let host: RoomKeyHost;
      try {
        host = new RoomKeyHost({
          roomId: setup.roomId,
          identity: setup.keys.identity,
          authKey,
          sink: deps.sink,
          firstEpoch,
          onEpoch: (epoch) => {
            lastEpochs.set(
              setup.roomId,
              Math.max(epoch, lastEpochs.get(setup.roomId) ?? 0),
            );
          },
          sendTo: (to, msg) => {
            deps.send({ kind: "key", to, wrapped: msg.wrapped });
          },
          onError: report,
          onBadHello: (id) => linkKeys(id, false),
          onGoodHello: (id) => linkKeys(id, true),
          schedule: deps.schedule,
        });
      } catch (err) {
        report(err); // an epoch past the last one there can be
        return null;
      }
      if (stopped) host.stop();
      // A failed first key reaches `report` through the host itself.
      else host.start().catch(() => undefined);
      return host;
    },
    (err: unknown) => {
      report(err);
      return null;
    },
  );
  let present = new Set<string>();
  const unsubscribe = subscribeRecordE2ee((msg: RecordE2ee) => {
    if (msg.kind === "key" || msg.to !== HOST_ID) return;
    // Only someone the room lists now, so their leave is seen; they say it again soon.
    if (!present.has(msg.from)) return;
    if (msg.kind === "cant") {
      cantHear(msg.from, msg.reason);
      return;
    }
    const hello = {
      type: "E2eeHello",
      public_key: msg.public_key,
      proof: msg.proof,
    };
    void ready.then((host) => host?.onHello(msg.from, hello));
  });
  return {
    hello: () => undefined,
    syncPeers: (ids) => {
      const next = new Set(ids);
      const gone = [...present].filter((id) => !next.has(id));
      present = next;
      if (gone.length === 0) return;
      void ready.then((host) => {
        for (const id of gone) host?.onLeave(id);
      });
    },
    stop: () => {
      stopped = true;
      unsubscribe();
      void ready.then((host) => host?.stop());
    },
  };
}

function personKeys(
  deps: LiveKeysDeps,
  setup: Extract<LiveE2eeSetup, { role: "person" }>,
  report: (err: unknown) => void,
): LiveKeys {
  const schedule = deps.schedule ?? realSchedule;
  let stopped = false;
  let cancelHello: () => void = () => undefined;
  const seat = JSON.stringify([setup.roomId, deps.localId]);
  forgetOtherSeats(seat);
  const ownKeys = exchangeKeys.get(seat) ?? generateExchangeKeys();
  if (!exchangeKeys.has(seat)) {
    exchangeKeys.set(seat, ownKeys);
    ownKeys.catch(() => exchangeKeys.delete(seat));
  }
  const ready: Promise<RoomKeyGuest | null> = linkAuthKey(
    setup.linkSecret,
  ).then(
    (authKey) =>
      new RoomKeyGuest({
        roomId: setup.roomId,
        participantId: deps.localId,
        hostFingerprint: setup.hostFingerprint,
        authKey,
        sink: deps.sink,
        send: (msg) => {
          deps.send({
            kind: "hello",
            public_key: msg.public_key,
            proof: msg.proof,
          });
        },
        onError: report,
        schedule: deps.schedule,
        exchangeKeys: () => ownKeys,
      }),
    (err: unknown) => {
      report(err);
      return null;
    },
  );
  // A tick every retry; once a key is held, a hello every few ticks.
  const ticksPerKeepalive = Math.round(HELLO_KEEPALIVE_MS / HELLO_RETRY_MS);
  let tick = 0;
  const onTick = (): void => {
    if (stopped) return;
    void ready
      .then((guest) => {
        if (!guest || stopped) return undefined; // nothing more to try
        cancelHello = schedule(onTick, HELLO_RETRY_MS);
        const due = guest.epoch === null || tick % ticksPerKeepalive === 0;
        tick += 1;
        return due ? guest.hello() : undefined;
      })
      .catch(report);
  };
  onTick();
  const unsubscribe = subscribeRecordE2ee((msg: RecordE2ee) => {
    if (msg.kind !== "key" || msg.from !== HOST_ID || msg.to !== deps.localId) {
      return;
    }
    const seal = { type: "E2eeKey", wrapped: msg.wrapped };
    void ready.then((guest) => guest?.onKey(seal));
  });
  return {
    syncPeers: () => undefined,
    hello: () => {
      void ready
        .then((guest) => (stopped ? undefined : guest?.hello()))
        .catch(report);
    },
    stop: () => {
      stopped = true;
      cancelHello();
      unsubscribe();
      void ready.then((guest) => guest?.stop());
    },
  };
}
