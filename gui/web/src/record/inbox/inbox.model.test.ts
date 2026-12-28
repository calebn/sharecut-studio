/**
 * Random days in the life of the inbox. The test acts only as the person, the
 * host, the clock and bad luck can; it never calls the loop. A failure prints
 * the seed, the path and the shortest sequence that shows it, and a seed replays
 * the same way every time (see `oneQueue`).
 *
 * CI runs the pinned seeds. To explore new ones, or to replay one:
 *
 *   INBOX_MODEL_SEED=random npx vitest run src/record/inbox/inbox.model
 *   INBOX_MODEL_SEED=<seed> [INBOX_MODEL_RUNS=<n>] npx vitest run ...
 */

import * as fc from "fast-check";
import { afterAll, beforeAll, describe, it } from "vitest";
import {
  BROKER_PORTS,
  SINK_PORTS,
  SLOW_PORTS,
  STORE_PORTS,
} from "../../test/inbox/modelPorts";
import { createModelWorld, type ModelWorld } from "../../test/inbox/modelWorld";
import { queue } from "../../test/inbox/oneQueue";

type Step = fc.AsyncCommand<object, ModelWorld>;

function step(
  name: string,
  run: (world: ModelWorld) => Promise<unknown>,
): Step {
  return {
    check: () => true,
    async run(_, world) {
      await run(world);
      await world.check();
    },
    toString: () => name,
  };
}

const guest = fc.constantFrom(0, 0, 0, 1, 2);
const take = fc.constantFrom(0, 0, 1);
const at = fc.nat(3);
const which = fc.constantFrom(0, 1);
const SECOND = 1000;
const HOUR = 3600 * SECOND;

const named = <T extends unknown[]>(
  name: string,
  arbitraries: { [K in keyof T]: fc.Arbitrary<T[K]> },
  run: (world: ModelWorld, ...args: T) => Promise<unknown>,
): fc.Arbitrary<Step> =>
  fc
    .tuple(...arbitraries)
    .map((args) =>
      step(`${name}(${(args as T).join()})`, (world) =>
        run(world, ...(args as T)),
      ),
    );

const clock = named(
  "advance",
  [
    fc.constantFrom(
      100,
      SECOND,
      6 * SECOND,
      31 * SECOND,
      300 * SECOND,
      HOUR,
      4 * HOUR,
    ),
  ],
  (w, ms) => w.advance(ms),
);
const long = named(
  "days",
  [fc.constantFrom(4 * 24 * HOUR, 15 * 24 * HOUR, 31 * 24 * HOUR)],
  async (w, ms) => {
    w.rig.clock.advance(ms);
    await w.advance(HOUR);
  },
);
const flip = named(
  "flip",
  [
    fc.constantFrom(
      "online" as const,
      "visible" as const,
      "hostReachable" as const,
      "capturing" as const,
    ),
  ],
  (w, flag) => w.flip(flag),
);
const record = named(
  "record",
  [guest, take, fc.constantFrom(false, false, false, true)],
  (w, g, t, two) => w.record(g, t, two),
);
const openLink = named(
  "openLink",
  [
    guest,
    at,
    which,
    fc.constantFrom(false, false, true),
    fc.constantFrom(true, true, false),
  ],
  (w, g, a, l, change, agree) => w.openLink(g, a, l, change, agree),
);
const withdraw = named("withdraw", [guest, at, take], (w, g, a, t) =>
  w.withdraw(g, a, t),
);
const sendAgain = named("sendAgain", [guest, at, at], (w, g, a, row) =>
  w.sendAgain(g, a, row),
);
const tryNow = named("tryNow", [guest, at], (w, g, a) => w.tryNow(g, a));
const tab = named(
  "tab",
  [
    guest,
    at,
    fc.constantFrom("open" as const, "close" as const, "reload" as const),
  ],
  (w, g, a, change) => w.tab(g, a, change),
);
const host = named(
  "host",
  [
    at,
    fc.constantFrom(
      "fetch" as const,
      "land" as const,
      "refuse" as const,
      "retire" as const,
      "review" as const,
    ),
  ],
  (w, a, event) => w.host(a, event),
);
const capability = named(
  "capability",
  [guest, which, fc.constantFrom("revoke" as const, "renew" as const)],
  (w, g, l, change) => w.capability(g, l, change),
);
const fault = named(
  "fault",
  [
    fc.constantFrom(
      "digest" as const,
      ...BROKER_PORTS,
      ...SINK_PORTS,
      ...STORE_PORTS,
    ),
    fc.constantFrom(
      "before" as const,
      "after" as const,
      "unreadable" as const,
      "delay" as const,
      "late" as const,
    ),
  ],
  (w, port, mode) =>
    w.fault(
      port,
      mode === "delay" || mode === "late"
        ? SLOW_PORTS.includes(port)
          ? mode
          : "before"
        : mode,
    ),
);
/* Its own command: a withdrawal during a hash is too rare a draw otherwise. */
const slowHash = named("slowHash", [], (w) => w.fault("digest", "delay"));
const hollow = named("hollowReplies", [fc.boolean()], (w, on) =>
  w.hollowReplies(on),
);
const roomTone = named("roomTone", [guest], (w, g) => w.roomTone(g));
const release = named("release", [], (w) => w.release());
const lock = named("lockFile", [guest], (w, g) => w.lock(g));
const closeDatabase = named("closeDatabase", [], (w) => w.closeDatabase());
const direct = named(
  "directRoute",
  [guest, take, fc.constantFrom(0, 0, 1)],
  (w, g, t, segment) => w.directRoute(g, t, segment),
);
const refuse = named(
  "refusePresigns",
  [fc.constantFrom("expired", "no_entitlement", null, null)],
  (w, reason) => w.refusePresigns(reason),
);
const spoil = named("spoil", [guest, take], (w, g, t) => w.spoil(g, t));
const jump = named(
  "jump",
  [fc.constantFrom(-400 * 24 * HOUR, -HOUR, HOUR, 40 * 24 * HOUR)],
  (w, ms) => w.jump(ms),
);

const COMMANDS = [
  clock,
  clock,
  clock,
  flip,
  record,
  record,
  roomTone,
  hollow,
  openLink,
  openLink,
  withdraw,
  withdraw,
  sendAgain,
  tryNow,
  tab,
  tab,
  host,
  host,
  capability,
  fault,
  fault,
  slowHash,
  slowHash,
  release,
  release,
  lock,
  closeDatabase,
  direct,
  refuse,
  spoil,
  jump,
  long,
];

/*
 * Pinned, so a change that does not touch the inbox cannot turn CI red.
 * 353637753 and -715243180 have each caught a fault within their first 120 runs.
 */
const PINNED = [20261222, 353637753, -715243180];
const asked = process.env.INBOX_MODEL_SEED;
/*
 * A day the random ones rarely draw: the link is revoked, `status` says so and
 * the `intent` after it is lost. No answer has refused the upload itself.
 */
const REVOKED_UNHEARD = async (world: ModelWorld): Promise<void> => {
  await world.capability(0, 0, "revoke");
  await world.fault("intent", "before");
  await world.record(0, 1, false);
  await world.check();
  /* The tab goes offline before it can ask again. */
  await world.flip("online");
  await world.check();
};
/* Undefined lets fast-check pick a seed; a failure prints it. */
const SEEDS = asked ? [asked === "random" ? undefined : Number(asked)] : PINNED;
const RUNS = Number(process.env.INBOX_MODEL_RUNS ?? (asked ? 300 : 120));
/* A pinned hang must name its seed before CI's 10 minute job limit ends it. */
const TIMEOUT_MS = asked ? 900_000 : 300_000;

describe("the guest inbox under random days", () => {
  beforeAll(() => queue.install());
  afterAll(() => queue.restore());

  it.each([true, false])(
    "keeps them for a revocation only status has named (locks %s)",
    async (locks) => {
      const world = await createModelWorld({ locks, channel: true });
      try {
        await world.begin();
        await REVOKED_UNHEARD(world);
        await world.finish();
      } finally {
        await world.stop();
      }
    },
    TIMEOUT_MS,
  );

  it.each(SEEDS)(
    "keeps its promises (seed %s)",
    async (seed) => {
      await fc.assert(
        fc.asyncProperty(
          fc.boolean(),
          fc.boolean(),
          fc.commands(COMMANDS, { maxCommands: 30, size: "medium" }),
          async (locks, channel, commands) => {
            const world = await createModelWorld({ locks, channel });
            try {
              await world.begin();
              await fc.asyncModelRun(
                () => ({ model: {}, real: world }),
                commands,
              );
              await world.finish();
            } finally {
              await world.stop();
            }
          },
        ),
        { numRuns: RUNS, ...(seed === undefined ? {} : { seed }) },
      );
    },
    TIMEOUT_MS,
  );
});
