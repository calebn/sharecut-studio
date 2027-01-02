import { describe, expect, it } from "vitest";
import { roomPeople } from "../record/roomPeople";
import { recordParticipant, recordSnapshot } from "../test/fixtures";
import type { NoteItem, TextNoteItem } from "./notesRailModel";
import type { RoomPhase } from "./roomPhase";
import type { RoomPerson, RoomViewInput } from "./roomViewModel";
import {
  gridColumns,
  LOOKING_IN_MAX,
  lookingInCount,
  lookingInLine,
  lostTakeDockLine,
  notePeek,
  roomViewerWidth,
  roomViewModel,
  tileProps,
} from "./roomViewModel";

const MAYA = { name: "Maya Okafor", colorIndex: 0 };
const JON = { name: "Jon", colorIndex: 3 };
const ANNEKE = { name: "Anneke de Vries", colorIndex: 1 };
const JOSS = { name: "Joss", colorIndex: 2 };
const ROSA = { name: "Rosa Diaz", colorIndex: 4 };

const LIVE: RoomPhase = { kind: "live", take: 1, clockSec: 724 };
const WAITING: RoomPhase = { kind: "waiting", host: "Maya" };

const host = (rest: Partial<RoomPerson> = {}): RoomPerson => ({
  role: "host",
  person: MAYA,
  presence: "live",
  ...rest,
});
const guest = (
  person: RoomPerson["person"],
  rest: Partial<RoomPerson> = {},
): RoomPerson => ({ role: "guest", person, presence: "live", ...rest });
const producer = (rest: Partial<RoomPerson> = {}): RoomPerson => ({
  role: "producer",
  person: ROSA,
  presence: "live",
  ...rest,
});

const base = (rest: Partial<RoomViewInput>): RoomViewInput => ({
  role: "guest",
  people: [],
  phase: LIVE,
  viewerWidth: "desktop",
  canRecord: true,
  ...rest,
});

const names = (tiles: ReturnType<typeof roomViewModel>["tiles"]) =>
  tiles.map((tile) =>
    tile.kind === "invite"
      ? "invite"
      : tile.props.presence === "placeholder"
        ? "placeholder"
        : tile.props.person.name,
  );

describe("roomViewModel tiles", () => {
  it("lists the host first for the host's own view, then the guests", () => {
    const model = roomViewModel(
      base({
        role: "host",
        people: [
          guest(JON),
          host({ you: true }),
          guest(ANNEKE, { presence: "joining" }),
        ],
      }),
    );
    expect(names(model.tiles)).toEqual([
      "Maya Okafor",
      "Jon",
      "Anneke de Vries",
      "invite",
    ]);
  });

  it("keeps a guest's own tile in place on the desktop", () => {
    const model = roomViewModel(
      base({ people: [host(), guest(JON, { you: true }), guest(ANNEKE)] }),
    );
    expect(names(model.tiles)).toEqual([
      "Maya Okafor",
      "Jon",
      "Anneke de Vries",
    ]);
  });

  it("leads with a guest's own tile on the phone", () => {
    const model = roomViewModel(
      base({
        viewerWidth: "phone",
        people: [host(), guest(JON, { you: true })],
      }),
    );
    expect(names(model.tiles)).toEqual(["Jon", "Maya Okafor"]);
  });

  it("omits a producer's own tile, since producers only listen", () => {
    const model = roomViewModel(
      base({
        role: "producer",
        people: [host(), guest(JON), producer({ you: true })],
      }),
    );
    expect(names(model.tiles)).toEqual(["Maya Okafor", "Jon"]);
    expect(model.listeners).toEqual([
      { key: "producer-Rosa Diaz", person: ROSA, label: "You" },
    ]);
  });

  it("drops left and declined producers from the listeners, not the tiles", () => {
    const people = [
      host({ you: true }),
      guest(JON),
      producer({ id: "p_1" }),
      producer({ id: "p_2", person: JOSS, presence: "left" }),
      producer({ id: "p_3", person: ANNEKE, presence: "declined" }),
    ];
    const model = roomViewModel(base({ role: "host", people }));
    expect(model.listeners.map((listener) => listener.key)).toEqual(["p_1"]);
    const without = roomViewModel(
      base({ role: "host", people: people.slice(0, 3) }),
    );
    expect(model.tiles).toEqual(without.tiles);
  });

  it("keeps the viewer's own producer avatar as You whatever its presence", () => {
    const model = roomViewModel(
      base({
        role: "producer",
        people: [host(), producer({ you: true, presence: "left" })],
      }),
    );
    expect(model.listeners).toEqual([
      { key: "producer-Rosa Diaz", person: ROSA, label: "You" },
    ]);
  });

  it("has no listeners when every producer has left", () => {
    const model = roomViewModel(
      base({
        role: "host",
        people: [host({ you: true }), producer({ presence: "left" })],
      }),
    );
    expect(model.listeners).toEqual([]);
  });

  it("fills a host's room with Invite slots up to four recorded people", () => {
    const solo = roomViewModel(
      base({ role: "host", people: [host({ you: true })] }),
    );
    expect(solo.tiles.filter((tile) => tile.kind === "invite")).toHaveLength(3);
    const full = roomViewModel(
      base({
        role: "host",
        people: [
          host({ you: true }),
          guest(JON),
          guest(ANNEKE),
          guest(JOSS),
          guest(ROSA),
        ],
      }),
    );
    expect(full.tiles.filter((tile) => tile.kind === "invite")).toHaveLength(0);
    expect(full.tiles).toHaveLength(5);
  });

  it("turns a declined guest's tile, and a guest who left before the take, into an Invite slot for the host", () => {
    const people = [
      host({ you: true }),
      guest(JON, { presence: "declined" }),
      guest(ANNEKE, { presence: "left" }),
      guest(JOSS),
    ];
    const kinds = (phase: RoomPhase) =>
      roomViewModel(base({ role: "host", people, phase })).tiles.map(
        (tile) => tile.kind,
      );
    expect(kinds(WAITING)).toEqual(["person", "person", "invite", "invite"]);
    expect(kinds({ kind: "countdown", secondsLeft: 3 })).toEqual([
      "person",
      "person",
      "invite",
      "invite",
    ]);
  });

  it("keeps a guest's tile when they drop during or after a take, but frees a declined one", () => {
    const people = [
      host({ you: true }),
      guest(JON, { presence: "declined" }),
      guest(ANNEKE, { presence: "left" }),
    ];
    for (const phase of [LIVE, { kind: "saved" } as const]) {
      const tiles = roomViewModel(base({ role: "host", people, phase })).tiles;
      expect(tiles.map((tile) => tile.kind)).toEqual([
        "person",
        "person",
        "invite",
        "invite",
      ]);
      expect(tiles[1]?.key).toContain("Anneke");
    }
  });

  it("keeps a declined guest's tile for a guest viewer and for a host who cannot invite", () => {
    const people = [host(), guest(JON, { presence: "declined" })];
    expect(
      roomViewModel(base({ role: "guest", people })).tiles.map((t) => t.kind),
    ).toEqual(["person", "person"]);
    expect(
      roomViewModel(base({ role: "host", invite: false, people })).tiles,
    ).toHaveLength(2);
  });

  it("never turns the host's own left tile into an Invite slot", () => {
    const model = roomViewModel(
      base({ role: "host", people: [host({ you: true, presence: "left" })] }),
    );
    expect(model.tiles[0]?.kind).toBe("person");
  });

  it("gives no Invite slots when the host has no invite handler", () => {
    const model = roomViewModel(
      base({ role: "host", invite: false, people: [host({ you: true })] }),
    );
    expect(model.tiles.some((tile) => tile.kind === "invite")).toBe(false);
  });

  it("gives guests and producers no Invite slots", () => {
    const model = roomViewModel(
      base({ people: [host(), guest(JON, { you: true })] }),
    );
    expect(model.tiles.some((tile) => tile.kind === "invite")).toBe(false);
  });
});

describe("roomViewModel columns", () => {
  it.each([
    [1, 1],
    [2, 2],
    [3, 2],
    [4, 2],
  ])("%i desktop tile(s) use %i column(s)", (count, columns) => {
    const people = [host(), guest(JON), guest(ANNEKE), guest(JOSS)].slice(
      0,
      count,
    );
    const model = roomViewModel(base({ people }));
    expect(model.columns).toBe(columns);
  });

  it("a lone phone tile is still a 2x2 grid", () => {
    const model = roomViewModel(
      base({ viewerWidth: "phone", people: [host({ you: true })] }),
    );
    expect(model.columns).toBe(2);
  });
});

describe("roomViewModel invite seats", () => {
  it("offers a seat for each place the room has left", () => {
    const invites = (recordedCap?: number) =>
      roomViewModel(
        base({
          role: "host",
          invite: true,
          recordedCap,
          people: [host({ you: true }), guest(JON)],
        }),
      ).tiles.filter((tile) => tile.kind === "invite").length;
    expect(invites()).toBe(2);
    expect(invites(4)).toBe(2);
    expect(invites(10)).toBe(8);
  });
});

describe("roomViewModel dock and rail", () => {
  it("passes the viewer's seat through and hides Comment until recording starts", () => {
    expect(roomViewModel(base({ phase: WAITING })).showComment).toBe(false);
    expect(
      roomViewModel(base({ phase: { kind: "countdown", secondsLeft: 3 } }))
        .showComment,
    ).toBe(false);
    expect(roomViewModel(base({ phase: LIVE })).showComment).toBe(true);
    expect(
      roomViewModel(base({ phase: { kind: "paused", clockSec: 4 } }))
        .showComment,
    ).toBe(true);
    expect(
      roomViewModel(
        base({ phase: { kind: "reconnecting", paused: false, clockSec: 43 } }),
      ).showComment,
    ).toBe(true);
    expect(roomViewModel(base({ phase: { kind: "saved" } })).showComment).toBe(
      false,
    );
    expect(
      roomViewModel(base({ role: "producer", phase: LIVE })).dockSeat,
    ).toBe("producer");
  });

  it("opens the rail by default for a desktop producer only", () => {
    expect(roomViewModel(base({ role: "producer" })).railOpen).toBe(true);
    expect(roomViewModel(base({ role: "guest" })).railOpen).toBe(false);
    expect(
      roomViewModel(base({ role: "producer", viewerWidth: "phone" })).railOpen,
    ).toBe(false);
  });

  it("follows the viewer's Notes choice when one is made", () => {
    expect(
      roomViewModel(base({ role: "guest", notesOpen: true })).railOpen,
    ).toBe(true);
    expect(
      roomViewModel(base({ role: "producer", notesOpen: false })).railOpen,
    ).toBe(false);
  });
});

describe("roomViewModel alerts", () => {
  it("shows host-offline to a guest whose host has left or dropped", () => {
    const left = roomViewModel(base({ people: [host({ presence: "left" })] }));
    expect(left.alerts).toEqual([
      { kind: "host-offline", name: "Maya Okafor" },
    ]);
    const dropped = roomViewModel(
      base({ people: [host({ connection: "lost" })] }),
    );
    expect(dropped.alerts).toEqual([
      { kind: "host-offline", name: "Maya Okafor" },
    ]);
  });

  it.each([
    ["live", LIVE],
    ["paused", { kind: "paused", take: 1, clockSec: 90 }],
    ["reconnecting", { kind: "reconnecting", paused: false, clockSec: 43 }],
  ] as const)(
    "shows host-offline to a guest while the take is %s",
    (_name, phase) => {
      expect(
        roomViewModel(base({ phase, people: [host({ presence: "left" })] }))
          .alerts,
      ).toEqual([{ kind: "host-offline", name: "Maya Okafor" }]);
    },
  );

  it.each([
    ["waiting", WAITING],
    ["countdown", { kind: "countdown", secondsLeft: 3 }],
    ["saving", { kind: "saving", savedPeople: 0, totalPeople: 1 }],
    ["saved", { kind: "saved" }],
  ] as const)(
    "shows no host-offline to a guest outside a take (%s)",
    (_name, phase) => {
      expect(
        roomViewModel(
          base({
            phase,
            people: [host({ presence: "left" }), host({ connection: "lost" })],
          }),
        ).alerts,
      ).toEqual([]);
      expect(
        roomViewModel(base({ phase, people: [host({ connection: "lost" })] }))
          .alerts,
      ).toEqual([]);
    },
  );

  it("never shows host-offline to the host", () => {
    const model = roomViewModel(
      base({ role: "host", people: [host({ you: true, presence: "left" })] }),
    );
    expect(model.alerts).toEqual([]);
  });

  it("never shows host-offline to a producer", () => {
    const model = roomViewModel(
      base({
        role: "producer",
        people: [host({ presence: "left" }), producer({ you: true })],
      }),
    );
    expect(model.alerts).toEqual([]);
  });

  it("passes the caller's other alerts through beside the derived one", () => {
    const model = roomViewModel(
      base({
        alerts: [{ kind: "mic-lost" }],
        people: [host({ presence: "left" })],
      }),
    );
    expect(model.alerts).toEqual([
      { kind: "host-offline", name: "Maya Okafor" },
      { kind: "mic-lost" },
    ]);
  });
});

describe("tileProps", () => {
  it("uses effectiveLive, so a muted person's ring rests", () => {
    const props = tileProps(
      guest(JON, { muted: true, level: 0.8, speaking: true }),
    );
    expect(props).toMatchObject({
      presence: "live",
      level: 0,
      speaking: false,
    });
  });

  it("maps a listener to the ear and a non-live person to their away state", () => {
    expect(tileProps(producer())).toMatchObject({ listener: true });
    expect(tileProps(guest(JON, { presence: "declined" }))).toEqual({
      presence: "declined",
      person: JON,
      host: false,
    });
  });

  it("marks the host's tile, live or away, and no other role's", () => {
    expect(tileProps(host())).toMatchObject({ presence: "live", host: true });
    expect(tileProps(host({ presence: "left" }))).toEqual({
      presence: "left",
      person: MAYA,
      host: true,
    });
    expect(tileProps(guest(JON))).toMatchObject({ host: false });
    expect(tileProps(producer())).toMatchObject({ host: false });
  });

  it("badges the host for a guest and a producer viewing the room", () => {
    for (const role of ["guest", "producer"] as const) {
      const view = roomViewModel({
        role,
        phase: LIVE,
        viewerWidth: "desktop",
        people: [host(), guest(JON), producer()],
      });
      const badged = view.tiles.flatMap((tile) =>
        tile.kind === "person" && "host" in tile.props && tile.props.host
          ? [tile.props.person.name]
          : [],
      );
      expect(badged).toEqual(["Maya Okafor"]);
    }
  });
});

const note = (
  id: string,
  time: string | null,
  rest: Partial<TextNoteItem> = {},
): TextNoteItem => ({
  id,
  kind: "note",
  author: { id: "p_rosa", name: "Rosa Diaz" },
  text: `Note ${id}`,
  time,
  ...rest,
});

describe("roomViewModel phone", () => {
  it("opens the sheet, not the rail, on a phone and follows the Notes choice", () => {
    const closed = roomViewModel(base({ viewerWidth: "phone" }));
    expect(closed.sheetOpen).toBe(false);
    expect(closed.notesOpen).toBe(false);
    const open = roomViewModel(
      base({ viewerWidth: "phone", notesOpen: true, role: "producer" }),
    );
    expect(open.sheetOpen).toBe(true);
    expect(open.railOpen).toBe(false);
    expect(open.notesOpen).toBe(true);
  });

  it("never opens the sheet on the desktop", () => {
    const model = roomViewModel(base({ notesOpen: true }));
    expect(model.sheetOpen).toBe(false);
    expect(model.railOpen).toBe(true);
    expect(model.notesOpen).toBe(true);
  });

  it("keeps a 2x2 grid in portrait and puts every tile in one row in landscape", () => {
    const people = [host({ you: true }), guest(JON), guest(ANNEKE)];
    expect(
      roomViewModel(base({ role: "host", viewerWidth: "phone", people }))
        .columns,
    ).toBe(2);
    expect(
      roomViewModel(
        base({ role: "host", viewerWidth: "phone-landscape", people }),
      ).columns,
    ).toBe(4);
    expect(
      roomViewModel(
        base({
          viewerWidth: "phone-landscape",
          people: [host(), guest(JON, { you: true })],
        }),
      ).columns,
    ).toBe(2);
  });

  it("leads with the viewer's own tile in landscape too", () => {
    const model = roomViewModel(
      base({
        viewerWidth: "phone-landscape",
        people: [host(), guest(JON, { you: true })],
      }),
    );
    expect(names(model.tiles)).toEqual(["Jon", "Maya Okafor"]);
  });

  it("shows the peek line in portrait only", () => {
    const notes = [note("a", "12:02")];
    expect(roomViewModel(base({ viewerWidth: "phone", notes })).peek).toEqual({
      author: "Rosa Diaz",
      text: "Note a",
      time: "12:02",
    });
    expect(
      roomViewModel(base({ viewerWidth: "phone-landscape", notes })).peek,
    ).toBeNull();
    expect(roomViewModel(base({ notes })).peek).toBeNull();
  });

  it("keeps the peek for a host in phone landscape", () => {
    const notes = [note("a", "12:02")];
    expect(
      roomViewModel(
        base({
          role: "host",
          viewerWidth: "phone-landscape",
          notes,
        }),
      ).peek,
    ).toEqual({ author: "Rosa Diaz", text: "Note a", time: "12:02" });
  });
});

describe("roomViewerWidth", () => {
  it("separates phone, phone landscape and desktop", () => {
    expect(roomViewerWidth("phone", false)).toBe("phone");
    expect(roomViewerWidth("phone", true)).toBe("phone-landscape");
    expect(roomViewerWidth("tablet", true)).toBe("desktop");
    expect(roomViewerWidth("desktop", false)).toBe("desktop");
  });
});

describe("notePeek", () => {
  it("is null without notes", () => {
    expect(notePeek([])).toBeNull();
  });

  it("takes the latest by the recording clock, not the list order", () => {
    const peek = notePeek([
      note("b", "12:09"),
      note("a", "12:02"),
      note("c", null),
    ]);
    expect(peek?.text).toBe("Note b");
  });

  it("names a marker", () => {
    const items = [
      note("a", "12:02"),
      { id: "m", kind: "marker", author: { name: "Rosa Diaz" }, time: "12:05" },
    ] satisfies NoteItem[];
    expect(notePeek(items)?.text).toBe("Marker");
  });

  it("takes the newest take's latest comment and carries its take", () => {
    const peek = notePeek([
      note("a", "0:42", { take: 1 }),
      note("b", "0:10", { take: 2 }),
    ]);
    expect(peek).toMatchObject({ text: "Note b", time: "0:10", take: 2 });
  });

  it("guard: leaves the take off in a one-take room", () => {
    expect(notePeek([note("a", "0:42")])).not.toHaveProperty("take");
  });
});

describe("roomViewModel host", () => {
  it("gives only the host a Record face, following the phase", () => {
    const people = [host({ you: true })];
    const face = (phase: RoomPhase) =>
      roomViewModel(base({ role: "host", people, phase })).record?.face;
    expect(face(WAITING)).toBe("idle");
    expect(face({ kind: "countdown", secondsLeft: 3 })).toBe("idle");
    expect(face(LIVE)).toBe("live");
    expect(face({ kind: "paused", clockSec: 12 })).toBe("paused");
    expect(face({ kind: "saved" })).toBe("idle");
    expect(roomViewModel(base({ role: "guest" })).record).toBeNull();
    expect(roomViewModel(base({ role: "producer" })).record).toBeNull();
  });

  it("has no Record face unless the host can start a take", () => {
    const people = [host({ you: true })];
    expect(
      roomViewModel(
        base({ role: "host", people, phase: WAITING, canRecord: false }),
      ).record,
    ).toBeNull();
    expect(
      roomViewModel({
        role: "host",
        people,
        phase: WAITING,
        viewerWidth: "desktop",
      }).record,
    ).toBeNull();
  });

  it("holds Record back with a reason while reconnecting", () => {
    const people = [host({ you: true })];
    expect(
      roomViewModel(
        base({
          role: "host",
          people,
          phase: { kind: "reconnecting", paused: false, clockSec: 43 },
        }),
      ).record,
    ).toEqual({ face: "idle", disabledReason: "Reconnecting" });
  });

  it("leaves Record enabled while a guest is still joining", () => {
    const people = [host({ you: true }), guest(JON, { presence: "joining" })];
    expect(
      roomViewModel(base({ role: "host", people, phase: WAITING })).record,
    ).toEqual({ face: "idle" });
    expect(
      roomViewModel(base({ role: "host", people, phase: LIVE })).record,
    ).toEqual({ face: "live" });
  });

  describe("a guest who has gone", () => {
    const viewers = ["host", "guest", "producer"] as const;
    const phases: RoomPhase[] = [
      WAITING,
      LIVE,
      { kind: "paused", clockSec: 5 } as RoomPhase,
      { kind: "saved" } as RoomPhase,
    ];
    const hostRow = recordParticipant({
      participant_id: "p_host",
      role: "host",
      display_name: "Maya Okafor",
    });
    const jonRow = (extra: Record<string, unknown>) =>
      recordParticipant({
        participant_id: "p_jon",
        display_name: "Jon",
        connected: false,
        ...extra,
      });
    const tilesFor = (
      role: (typeof viewers)[number],
      phase: RoomPhase,
      jon: ReturnType<typeof jonRow>,
      tookPart: boolean,
    ) =>
      roomViewModel(
        base({
          role,
          phase,
          people: roomPeople(
            recordSnapshot({
              state: "lobby",
              participants: [hostRow, jon],
              takes: tookPart
                ? ([
                    {
                      take_index: 0,
                      session_start_wall_ms: 0,
                      session_start_iso: "",
                      pauses: [],
                      consented_participant_ids: ["p_jon"],
                    },
                  ] as never)
                : [],
            }),
            { youId: role === "host" ? "p_host" : "p_viewer" },
          ),
        }),
      ).tiles.filter(
        (tile) =>
          tile.kind === "person" &&
          tile.props.presence !== "placeholder" &&
          tile.props.person.name === "Jon",
      );

    it.each(
      viewers.flatMap((role) =>
        phases.flatMap((phase) =>
          [true, false].map((consented) => [role, phase, consented] as const),
        ),
      ),
    )(
      "leaves no tile for %s when they never took part (%j, consented %s)",
      (role, phase, consented) => {
        expect(
          tilesFor(role, phase, jonRow({ consented }), false),
        ).toHaveLength(0);
      },
    );

    it.each(
      viewers.flatMap((role) => phases.map((phase) => [role, phase] as const)),
    )(
      "keeps a tile reading Left for %s once they took part (%j)",
      (role, phase) => {
        const tiles = tilesFor(role, phase, jonRow({ consented: true }), true);
        if (role === "host" && phase.kind === "waiting") {
          expect(tiles).toHaveLength(0);
          return;
        }
        expect(tiles).toHaveLength(1);
        expect(tiles[0]).toMatchObject({ props: { presence: "left" } });
      },
    );

    it("keeps the host's own tile when they drop before any take", () => {
      const model = roomViewModel(
        base({
          role: "guest",
          phase: WAITING,
          people: [host({ presence: "left" }), guest(JON)],
        }),
      );
      expect(names(model.tiles)).toContain("Maya Okafor");
    });
  });

  it("lets the host record past a guest whose device can't record, and says so", () => {
    const people = roomPeople(
      recordSnapshot({
        state: "lobby",
        start_blockers: [],
        participants: [
          recordParticipant({
            participant_id: "p_host",
            role: "host",
            display_name: "Maya",
          }),
          recordParticipant({
            participant_id: "p_ava",
            display_name: "Ava",
            consented: null,
            storage_blocked: true,
          }),
        ],
      }),
      { youId: "p_host" },
    );
    const model = roomViewModel(base({ role: "host", people, phase: WAITING }));
    expect(model.record?.disabledReason).toBeUndefined();
    expect(model.record).toEqual({ face: "idle" });
    expect(model.alerts).toContainEqual(
      expect.objectContaining({ kind: "guest-cant-record", name: "Ava" }),
    );
    expect(names(model.tiles)).toContain("Ava");
    expect(
      roomViewModel(base({ role: "host", people, phase: LIVE })).alerts,
    ).toEqual([{ kind: "guest-cant-record", name: "Ava", subject: "p_ava" }]);
    expect(
      roomViewModel(base({ role: "guest", people, phase: WAITING })).alerts,
    ).toEqual([]);
  });

  it("raises one can't-record alert per blocked guest", () => {
    const people = [
      host({ you: true }),
      guest(JON, { id: "p_jon", presence: "cantRecord" }),
      guest(JOSS, { id: "p_joss", presence: "cantRecord" }),
    ];
    expect(
      roomViewModel(base({ role: "host", people, phase: WAITING })).alerts,
    ).toEqual([
      { kind: "guest-cant-record", name: "Jon", subject: "p_jon" },
      { kind: "guest-cant-record", name: "Joss", subject: "p_joss" },
    ]);
  });

  it("lets a host with no guests record a solo take", () => {
    const model = roomViewModel(
      base({ role: "host", people: [host({ you: true })], phase: WAITING }),
    );
    expect(model.record).toEqual({ face: "idle" });
    expect(names(model.tiles)).toEqual([
      "Maya Okafor",
      "invite",
      "invite",
      "invite",
    ]);
  });

  it("keys tiles and listeners by id, falling back to role and name", () => {
    const model = roomViewModel(
      base({
        role: "host",
        people: [
          host({ you: true }),
          guest(JON, { id: "p_2" }),
          guest(JON, { id: "p_3" }),
          guest(JON),
          producer({ id: "p_9" }),
        ],
      }),
    );
    expect(
      model.tiles.filter((t) => t.kind === "person").map((t) => t.key),
    ).toEqual(["host-Maya Okafor", "p_2", "p_3", "guest-Jon"]);
    expect(model.listeners.map((l) => l.key)).toEqual(["p_9"]);
  });

  it("reads the saving percent into the dock line when it is given", () => {
    const saving = (percent?: number): RoomPhase => ({
      kind: "saving",
      savedPeople: 1,
      totalPeople: 3,
      percent,
    });
    expect(
      roomViewModel(base({ role: "guest", phase: saving(64) })).dock,
    ).toMatchObject({
      kind: "status",
      text: "Saving · 64% · keep this page open",
    });
    expect(
      roomViewModel(base({ role: "guest", phase: saving() })).dock,
    ).toMatchObject({
      kind: "status",
      text: "Saving · 1 of 3 · keep this page open",
    });
  });

  it("replaces the dock controls with a saving line while the take saves", () => {
    const model = roomViewModel(
      base({
        role: "host",
        phase: { kind: "saving", savedPeople: 2, totalPeople: 3 },
      }),
    );
    expect(model.dock).toEqual({
      kind: "status",
      text: "Saving · 2 of 3 · keep this page open",
    });
    expect(roomViewModel(base({ role: "host", phase: LIVE })).dock).toEqual({
      kind: "controls",
    });
  });
});

describe("roomViewModel dock", () => {
  const onAir: RoomPhase[] = [
    LIVE,
    { kind: "paused", clockSec: 4 },
    { kind: "reconnecting", paused: false, clockSec: 43 },
    { kind: "reconnecting", paused: true },
  ];

  it.each(onAir)("holds a guest's Leave on air (%j)", (phase) => {
    expect(roomViewModel(base({ role: "guest", phase })).dock).toEqual({
      kind: "controls",
      leaveHeld: "You can leave after this take.",
    });
  });

  describe("once the host has been gone long enough", () => {
    const device = { hostGoneLong: true };
    const long =
      "Leaving stops recording on this device. Keep this page open so it can reach the host.";
    const short =
      "Leaving stops recording here. Keep this page open to send it.";

    it.each(onAir)(
      "lets a guest leave on air and warns on a laptop (%j)",
      (phase) => {
        expect(
          roomViewModel(base({ role: "guest", phase, device })).dock,
        ).toEqual({ kind: "controls", leaveWarning: long });
      },
    );

    it.each(["phone", "phone-landscape"] as const)(
      "asks for a second press on a phone with the short warning (%s)",
      (viewerWidth) => {
        expect(
          roomViewModel(
            base({ role: "guest", phase: LIVE, device, viewerWidth }),
          ).dock,
        ).toEqual({
          kind: "controls",
          leaveWarning: short,
          leaveConfirm: true,
        });
      },
    );

    it("lets Leave through while the keeper is still recording, which is what leaving ends", () => {
      expect(
        roomViewModel(
          base({
            role: "guest",
            phase: LIVE,
            device: { hostGoneLong: true, finishing: true },
          }),
        ).dock,
      ).toEqual({ kind: "controls", leaveWarning: long });
    });

    it("still holds Leave while room tone records", () => {
      expect(
        roomViewModel(
          base({
            role: "guest",
            phase: LIVE,
            device: { hostGoneLong: true, capturingTone: true },
          }),
        ).dock,
      ).toEqual({
        kind: "controls",
        leaveHeld: "Finish or cancel the room tone first",
      });
    });

    it("says nothing outside a take", () => {
      expect(
        roomViewModel(base({ role: "guest", phase: WAITING, device })).dock,
      ).toEqual({ kind: "controls" });
    });

    it("leaves a host's dock alone", () => {
      expect(
        roomViewModel(base({ role: "host", phase: LIVE, device })).dock,
      ).toEqual({ kind: "controls" });
    });
  });

  it("keeps holding a guest's Leave while the wait is not over", () => {
    expect(
      roomViewModel(
        base({ role: "guest", phase: LIVE, device: { hostGoneLong: false } }),
      ).dock,
    ).toEqual({
      kind: "controls",
      leaveHeld: "You can leave after this take.",
    });
  });

  it("holds a guest's Leave while their recording uploads", () => {
    expect(
      roomViewModel(
        base({
          role: "guest",
          device: { uploading: true },
          phase: {
            kind: "saving",
            savedPeople: 0,
            totalPeople: 1,
            percent: 40,
          },
        }),
      ).dock,
    ).toEqual({
      kind: "status",
      text: "Saving · 40% · keep this page open",
      leaveHeld: "Your recording is still saving",
    });
  });

  it("holds a guest's Leave while the server has the file and this device's count is not known yet", () => {
    expect(
      roomViewModel(
        base({
          role: "guest",
          device: { verifying: true },
          phase: { kind: "saving", savedPeople: 0, totalPeople: 1 },
        }),
      ).dock,
    ).toEqual({
      kind: "status",
      text: "Saving · 0 of 1 · keep this page open",
      leaveHeld: "Your recording is still saving",
    });
  });

  it("lets Leave go once the saving has failed, even while the count is unknown", () => {
    expect(
      roomViewModel(
        base({
          role: "guest",
          device: { verifying: true },
          phase: {
            kind: "saving",
            savedPeople: 0,
            totalPeople: 1,
            failed: true,
          },
        }),
      ).dock,
    ).toEqual({ kind: "controls" });
  });

  it("keeps Leave free while a saving line has no upload behind it", () => {
    expect(
      roomViewModel(
        base({
          role: "guest",
          phase: { kind: "saving", savedPeople: 0, totalPeople: 1 },
        }),
      ).dock,
    ).toEqual({
      kind: "status",
      text: "Saving · 0 of 1 · keep this page open",
    });
  });

  it("holds Leave while capture finishes, in any phase after Stop", () => {
    const device = { finishing: true };
    const failed: RoomPhase = {
      kind: "saving",
      savedPeople: 0,
      totalPeople: 1,
      failed: true,
    };
    expect(
      roomViewModel(base({ role: "guest", device, phase: failed })).dock,
    ).toEqual({
      kind: "controls",
      leaveHeld: "Your recording is still finishing",
    });
    expect(
      roomViewModel(base({ role: "guest", device, phase: { kind: "saved" } }))
        .dock,
    ).toEqual({
      kind: "done",
      text: "Saved to project. You can close this page.",
      leaveHeld: "Your recording is still finishing",
    });
  });

  it("holds Leave while this device records room tone", () => {
    expect(
      roomViewModel(
        base({
          role: "guest",
          device: { capturingTone: true },
          phase: WAITING,
        }),
      ).dock,
    ).toEqual({
      kind: "controls",
      leaveHeld: "Finish or cancel the room tone first",
    });
  });

  it("releases Leave once saving stopped", () => {
    expect(
      roomViewModel(
        base({
          role: "guest",
          phase: {
            kind: "saving",
            savedPeople: 0,
            totalPeople: 1,
            failed: true,
          },
        }),
      ).dock,
    ).toEqual({ kind: "controls" });
  });

  it("keeps the guest controls and releases Leave while waiting on Finish saving", () => {
    expect(
      roomViewModel(
        base({
          role: "guest",
          phase: {
            kind: "saving",
            savedPeople: 0,
            totalPeople: 1,
            needsFinish: true,
          },
          device: { uploading: true },
        }),
      ).dock,
    ).toEqual({ kind: "controls" });
  });

  it("names guests who need to press Finish saving in the host dock", () => {
    expect(
      roomViewModel(
        base({
          role: "host",
          phase: {
            kind: "saving",
            savedPeople: 1,
            totalPeople: 2,
            needsFinishNames: ["Ava"],
          },
        }),
      ).dock,
    ).toEqual({
      kind: "status",
      text: "Saving · 1 of 2 · Ava needs to press Finish saving",
    });
    expect(
      roomViewModel(
        base({
          role: "host",
          phase: {
            kind: "saving",
            savedPeople: 1,
            totalPeople: 4,
            needsFinishNames: ["Ava", "Bo", "Cy"],
          },
        }),
      ).dock,
    ).toEqual({
      kind: "status",
      text: "Saving · 1 of 4 · Ava, Bo, and Cy need to press Finish saving",
    });
  });

  it("gives a saved guest the closing line and Done", () => {
    expect(
      roomViewModel(base({ role: "guest", phase: { kind: "saved" } })).dock,
    ).toEqual({
      kind: "done",
      text: "Saved to project. You can close this page.",
    });
  });

  it("tells a guest whose take was not recorded so, never that it is saved", () => {
    const dock = roomViewModel(
      base({
        role: "guest",
        people: [host(), guest(JON, { you: true })],
        phase: { kind: "not-recorded", take: 2 },
      }),
    ).dock;
    expect(dock).toEqual({
      kind: "done",
      text: "Take 2 wasn't recorded on this device. Let Maya Okafor know.",
    });
  });

  it("tells a guest whose mic stopped that part of the take is missing and how much is saved, never that it is saved", () => {
    expect(
      roomViewModel(
        base({
          role: "guest",
          people: [host(), guest(JON, { you: true })],
          phase: {
            kind: "partly-saved",
            take: 1,
            keptSec: 760,
            takeSec: 902,
            missingSec: 142,
          },
        }),
      ).dock,
    ).toEqual({
      kind: "done",
      text: "Part of take 1 is missing. 12:40 of 15:02 is saved to the project. Let Maya Okafor know.",
    });
  });

  it("names the host as the host when the room has none to name", () => {
    expect(
      roomViewModel(
        base({
          role: "guest",
          phase: { kind: "not-recorded", take: 1 },
        }),
      ).dock,
    ).toEqual({
      kind: "done",
      text: "Take 1 wasn't recorded on this device. Let the host know.",
    });
  });

  it("names every short take in the dock line when more than one came up short", () => {
    expect(
      lostTakeDockLine(
        {
          kind: "partly-saved",
          take: 1,
          keptSec: 40,
          takeSec: 60,
          missingSec: 20,
          shortTakes: [
            { take: 1, notRecorded: false },
            { take: 2, notRecorded: true },
            { take: 4, notRecorded: false },
          ],
        },
        "Hana",
      ),
    ).toBe(
      "Some of your recording is missing from takes 1, 2 and 4. Let Hana know.",
    );
    expect(
      lostTakeDockLine(
        {
          kind: "not-recorded",
          take: 3,
          shortTakes: [
            { take: 1, notRecorded: true },
            { take: 3, notRecorded: true },
          ],
        },
        "",
      ),
    ).toBe("Takes 1 and 3 weren't recorded on this device. Let the host know.");
  });

  it("names the host as the host in the spoken lost-take line when no name is known", () => {
    expect(lostTakeDockLine({ kind: "not-recorded", take: 3 }, "")).toBe(
      "Take 3 wasn't recorded on this device. Let the host know.",
    );
    expect(lostTakeDockLine({ kind: "saved" }, "Hana")).toBeNull();
  });

  it("never gives Done or a held Leave to a host or a producer", () => {
    for (const role of ["host", "producer"] as const) {
      expect(
        roomViewModel(base({ role, phase: { kind: "saved" } })).dock,
      ).toEqual({ kind: "controls" });
      expect(roomViewModel(base({ role, phase: LIVE })).dock).toEqual({
        kind: "controls",
      });
    }
  });
});

describe("gridColumns", () => {
  it.each([
    ["desktop", 1, 1],
    ["desktop", 4, 2],
    ["desktop", 5, 3],
    ["desktop", 9, 3],
    ["desktop", 10, 4],
    ["phone", 1, 2],
    ["phone", 10, 2],
    ["phone", 4, 2],
    ["phone-landscape", 0, 1],
    ["phone-landscape", 3, 3],
    ["phone-landscape", 6, 4],
    ["phone-landscape", 8, 4],
    ["phone-landscape", 10, 5],
  ] as const)(
    "%s with %i tile(s) uses %i column(s)",
    (width, tiles, columns) => {
      expect(gridColumns(width, tiles)).toBe(columns);
    },
  );
});

describe("phoneDock", () => {
  it.each([
    ["guest", "phone", true],
    ["producer", "phone", true],
    ["host", "phone", false],
    ["guest", "phone-landscape", false],
    ["guest", "desktop", false],
    ["producer", "desktop", false],
  ] as const)("%s on %s is %s", (role, viewerWidth, expected) => {
    expect(roomViewModel(base({ role, viewerWidth })).phoneDock).toBe(expected);
  });
});

describe("labelledDock", () => {
  it.each([
    ["phone", true],
    ["phone-landscape", false],
    ["desktop", false],
  ] as const)("host on %s is %s", (viewerWidth, expected) => {
    expect(
      roomViewModel(base({ role: "host", viewerWidth })).labelledDock,
    ).toBe(expected);
  });
});

describe("lookingInLine", () => {
  it.each([
    [0, null],
    [-1, null],
    [1, "Someone with the producer link is looking in"],
    [3, "3 people with the producer link are looking in"],
  ])("%i reads %j", (count, line) => {
    expect(lookingInLine(count)).toBe(line);
  });
});

describe("lookingInCount", () => {
  it.each<[unknown, number]>([
    [1, 1],
    [4, 4],
    [LOOKING_IN_MAX, LOOKING_IN_MAX],
    [LOOKING_IN_MAX + 1, 0],
    [Number.MAX_SAFE_INTEGER, 0],
    [Number.POSITIVE_INFINITY, 0],
    [0, 0],
    [-2, 0],
    [2.5, 0],
    [Number.NaN, 0],
    ["3", 0],
    [true, 0],
    [null, 0],
    [undefined, 0],
  ])("reads %j from the wire as %i", (raw, count) => {
    expect(lookingInCount(raw)).toBe(count);
  });

  it("gives no line for a value that is not a count", () => {
    expect(lookingInLine(2.5)).toBeNull();
    expect(lookingInLine(LOOKING_IN_MAX + 1)).toBeNull();
    expect(lookingInLine(Number.NaN)).toBeNull();
  });
});

describe("roomViewModel during Quiet please", () => {
  const PRE: RoomPhase = { kind: "preroll", secondsLeft: 2 };
  const people = [host({ you: true }), guest(JON), producer()];

  it("puts the numeral on every recorded tile for every role", () => {
    for (const role of ["host", "guest", "producer"] as const) {
      const model = roomViewModel({
        role,
        people,
        phase: PRE,
        viewerWidth: "desktop",
        invite: false,
      });
      const numerals = model.tiles.map((tile) =>
        tile.kind === "person" && "numeral" in tile.props
          ? tile.props.numeral
          : undefined,
      );
      expect(numerals).toEqual([2, 2]);
    }
  });

  it("shows no numeral in the hold after 1", () => {
    const model = roomViewModel({
      role: "guest",
      people,
      phase: { kind: "preroll", secondsLeft: null },
      viewerWidth: "desktop",
    });
    for (const tile of model.tiles) {
      if (tile.kind === "person" && "numeral" in tile.props) {
        expect(tile.props.numeral).toBeUndefined();
      }
    }
  });

  it("gives the host the countdown face with its numeral, and others no Record", () => {
    const hostModel = roomViewModel({
      role: "host",
      people,
      phase: PRE,
      viewerWidth: "desktop",
      canRecord: true,
    });
    expect(hostModel.record).toEqual({ face: "countdown", numeral: 2 });
    expect(
      roomViewModel({
        role: "guest",
        people,
        phase: PRE,
        viewerWidth: "desktop",
      }).record,
    ).toBeNull();
  });

  it("frees a place for a guest who left, as the room-tone countdown does", () => {
    const model = roomViewModel({
      role: "host",
      people: [host({ you: true }), guest(JON, { presence: "left" })],
      phase: PRE,
      viewerWidth: "desktop",
    });
    expect(model.tiles.filter((tile) => tile.kind === "person")).toHaveLength(
      1,
    );
  });
});

describe("roomViewModel dock while video is unsent", () => {
  const videoLine = "Video not sent yet · keep this page open";
  const dockFor = (role: "guest" | "host") =>
    roomViewModel({
      role,
      people: [],
      phase: { kind: "recording-ended" },
      viewerWidth: "desktop",
      device: { videoLine },
    }).dock;

  it("shows the guest the video line in place of the controls", () => {
    expect(dockFor("guest")).toEqual({ kind: "status", text: videoLine });
  });

  it("leaves the host's controls alone", () => {
    expect(dockFor("host")).toEqual({ kind: "controls" });
  });
});
