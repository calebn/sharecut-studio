import type { HostRoomKeys } from "../e2ee/hostRoomKeys";
import {
  RoomKeyGuest,
  RoomKeyHost,
  type RoomKeySink,
  type Schedule,
} from "../e2ee/roomKeys";
import { linkAuthKey } from "../e2ee/roomKeyWrap";
import { type RecordE2ee, subscribeRecordE2ee } from "./e2eeBus";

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
      readonly firstEpoch: number;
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
  stop(): void;
};

export type LiveKeysDeps = {
  setup: LiveE2eeSetup;
  localId: string;
  sink: RoomKeySink;
  send: SendE2ee;
  onError: (err: unknown) => void;
  schedule?: Schedule;
};

const realSchedule: Schedule = (fn, ms) => {
  const id = setTimeout(fn, ms);
  return () => clearTimeout(id);
};

export function startLiveKeys(deps: LiveKeysDeps): LiveKeys {
  return deps.setup.role === "host"
    ? hostKeys(deps, deps.setup)
    : personKeys(deps, deps.setup);
}

function hostKeys(
  deps: LiveKeysDeps,
  setup: Extract<LiveE2eeSetup, { role: "host" }>,
): LiveKeys {
  let stopped = false;
  const ready = linkAuthKey(setup.keys.linkSecret).then((authKey) => {
    const host = new RoomKeyHost({
      roomId: setup.roomId,
      identity: setup.keys.identity,
      authKey,
      sink: deps.sink,
      firstEpoch: setup.firstEpoch,
      sendTo: (to, msg) => {
        deps.send({ kind: "key", to, wrapped: msg.wrapped });
      },
      onError: deps.onError,
      schedule: deps.schedule,
    });
    if (stopped) host.stop();
    else host.start().catch(deps.onError);
    return host;
  });
  ready.catch(deps.onError);
  let present = new Set<string>();
  const unsubscribe = subscribeRecordE2ee((msg: RecordE2ee) => {
    if (msg.kind !== "hello" || msg.to !== HOST_ID) return;
    const hello = {
      type: "E2eeHello",
      public_key: msg.public_key,
      proof: msg.proof,
    };
    void ready.then((host) => host.onHello(msg.from, hello));
  });
  return {
    syncPeers: (ids) => {
      const next = new Set(ids);
      const gone = [...present].filter((id) => !next.has(id));
      present = next;
      if (gone.length === 0) return;
      void ready.then((host) => {
        for (const id of gone) host.onLeave(id);
      });
    },
    stop: () => {
      stopped = true;
      unsubscribe();
      void ready.then((host) => host.stop());
    },
  };
}

function personKeys(
  deps: LiveKeysDeps,
  setup: Extract<LiveE2eeSetup, { role: "person" }>,
): LiveKeys {
  const schedule = deps.schedule ?? realSchedule;
  let stopped = false;
  let cancelHello: () => void = () => undefined;
  const ready = linkAuthKey(setup.linkSecret).then((authKey) => {
    return new RoomKeyGuest({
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
      onError: deps.onError,
      schedule: deps.schedule,
    });
  });
  // A tick every retry; once a key is held, a hello every few ticks.
  const ticksPerKeepalive = Math.round(HELLO_KEEPALIVE_MS / HELLO_RETRY_MS);
  let tick = 0;
  const onTick = (): void => {
    if (stopped) return;
    cancelHello = schedule(onTick, HELLO_RETRY_MS);
    void ready
      .then((guest) => {
        const due = guest.epoch === null || tick % ticksPerKeepalive === 0;
        tick += 1;
        return due ? guest.hello() : undefined;
      })
      .catch(deps.onError);
  };
  onTick();
  const unsubscribe = subscribeRecordE2ee((msg: RecordE2ee) => {
    if (msg.kind !== "key" || msg.from !== HOST_ID || msg.to !== deps.localId) {
      return;
    }
    const seal = { type: "E2eeKey", wrapped: msg.wrapped };
    void ready.then((guest) => guest.onKey(seal));
  });
  return {
    syncPeers: () => undefined,
    stop: () => {
      stopped = true;
      cancelHello();
      unsubscribe();
      void ready.then((guest) => guest.stop());
    },
  };
}
