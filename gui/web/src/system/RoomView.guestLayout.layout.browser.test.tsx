import { createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import { page, userEvent } from "vitest/browser";
import { RoomView, type RoomViewProps } from "./RoomView";
import type { RoomPhase } from "./roomPhase";
import type { RoomPerson } from "./roomViewModel";

let host: HTMLElement | undefined;
let root: Root | undefined;

afterEach(() => {
  root?.unmount();
  host?.remove();
  root = undefined;
  host = undefined;
});

const frame = () => new Promise((resolve) => requestAnimationFrame(resolve));
const noop = () => {};

const ME: RoomPerson = {
  role: "guest",
  person: { name: "Ava", colorIndex: 0 },
  you: true,
  presence: "live",
  connection: "good",
  level: 1,
  speaking: true,
};
const OTHERS: RoomPerson[] = [
  {
    role: "host",
    person: { name: "Maya", colorIndex: 1 },
    presence: "live",
    connection: "good",
    level: 1,
    speaking: true,
  },
  {
    role: "guest",
    person: { name: "Bo", colorIndex: 2 },
    presence: "live",
    connection: "good",
    level: 1,
    speaking: true,
  },
  {
    role: "guest",
    person: { name: "Cy", colorIndex: 3 },
    presence: "live",
    connection: "good",
    level: 1,
    speaking: true,
  },
];

async function render(
  width: number,
  height: number,
  props: Partial<RoomViewProps> & Pick<RoomViewProps, "seat" | "phase">,
) {
  await page.viewport(width, height);
  const roomHost = document.createElement("div");
  host = roomHost;
  roomHost.style.cssText = `inline-size:${width}px;block-size:${height}px;`;
  document.body.appendChild(roomHost);
  root = createRoot(roomHost);
  root.render(
    createElement(RoomView, {
      title: "Aligned dialogue",
      people: [ME],
      notes: [],
      selfName: "Ava",
      onSendNote: noop,
      onSelfPress: noop,
      onLeave: noop,
      onMute: noop,
      onComment: noop,
      lookingIn: 0,
      ...props,
    }),
  );
  for (const [font, sample] of [
    ['400 16px "IBM Plex Sans"', "Aligned dialogue"],
    ['600 16px "IBM Plex Sans"', "You're not being recorded."],
  ]) {
    const faces = await document.fonts.load(font, sample);
    expect(faces.length, `${font} face loaded`).toBeGreaterThan(0);
    expect(faces.every((face) => face.status === "loaded")).toBe(true);
  }
  await document.fonts.ready;
  await expect
    .poll(() => {
      return Boolean(
        roomHost.querySelector(".sys-room-view-header") &&
          roomHost.querySelector(".sys-dock"),
      );
    })
    .toBe(true);
  await frame();
  await frame();
  return roomHost;
}

const rect = (el: Element) => el.getBoundingClientRect();
const LIVE = { kind: "live", take: 1, clockSec: 60 } as const;
// The level ring grows to 8 px past the avatar when its owner speaks; 1 px more keeps a visible gap.
const CLEAR_PX = 9;

describe("standalone desktop Comments", () => {
  it.each([{ direction: "ltr" }, { direction: "rtl" }])(
    "keeps participant names and Comments usable at twice the default text size in $direction",
    async ({ direction }) => {
      const html = document.documentElement;
      const fontSize = html.style.fontSize;
      const dir = html.dir;
      html.style.fontSize = "200%";
      html.dir = direction;
      const send = vi.fn();
      try {
        const room = await render(768, 900, {
          seat: "guest",
          phase: LIVE,
          viewerWidth: "desktop",
          people: [...OTHERS, ME],
          defaultNotesOpen: true,
          onSendNote: send,
        });
        const rail = room.querySelector(".sys-room-view-rail") as HTMLElement;
        const stage = room.querySelector(".sys-room-view-stage") as HTMLElement;
        const names = Array.from(
          room.querySelectorAll<HTMLElement>(".sys-room-name"),
        );
        expect(names.map((name) => name.textContent).sort()).toEqual([
          "Ava",
          "Bo",
          "Cy",
          "Maya",
        ]);
        for (const name of names) {
          const text = document.createRange();
          text.selectNodeContents(name);
          expect(
            name.clientWidth,
            `${name.textContent} has room for text`,
          ).toBeGreaterThan(0);
          expect(rect(name).width).toBeGreaterThanOrEqual(
            text.getBoundingClientRect().width - 0.5,
          );
        }
        expect(stage.scrollWidth).toBeLessThanOrEqual(stage.clientWidth + 1);
        expect(rail.scrollWidth).toBeLessThanOrEqual(rail.clientWidth + 1);
        const composer = page.getByRole("textbox", { name: "Add a comment" });
        await composer.fill("I can still see the room");
        await userEvent.tab();
        const post = page.getByRole("button", { name: "Post", exact: true });
        await expect.element(post).toHaveFocus();
        await userEvent.keyboard("{Enter}");
        expect(send).toHaveBeenCalledWith(
          expect.objectContaining({ text: "I can still see the room" }),
        );
      } finally {
        html.style.fontSize = fontSize;
        html.dir = dir;
      }
    },
  );
});

describe("the own tile's Devices cue on the guest page", () => {
  it.each([
    { clipped: 0, alert: false },
    { clipped: 12, alert: false },
    { clipped: 100, alert: true },
  ])(
    "keeps Devices readable with $clipped clips at 200% text",
    async (badges) => {
      const zoom = document.documentElement.style.fontSize;
      document.documentElement.style.fontSize = "200%";
      const openDevices = vi.fn();
      try {
        const room = await render(320, 640, {
          seat: "guest",
          phase: LIVE,
          viewerWidth: "phone",
          people: [{ ...ME, ...badges }, OTHERS[0] as RoomPerson],
          onSelfPress: openDevices,
        });
        const tile = room.querySelector(
          ".sys-room-tile:has(.sys-room-devices)",
        ) as Element;
        const cue = tile.querySelector(".sys-room-devices") as Element;
        const label = document.createRange();
        label.selectNode(cue.lastChild as Node);
        const text = label.getBoundingClientRect();

        expect(rect(cue).left).toBeGreaterThan(rect(tile).left);
        expect(rect(cue).right).toBeLessThan(rect(tile).right);
        expect(text.left).toBeGreaterThanOrEqual(rect(cue).left);
        expect(text.right).toBeLessThanOrEqual(rect(cue).right);
        const badgeRow = tile.querySelector(".sys-room-badges");
        expect(Boolean(badgeRow)).toBe(badges.clipped > 0);
        if (badgeRow) {
          const face = tile.querySelector(".sys-room-face") as Element;
          expect(rect(cue).bottom).toBeLessThan(rect(badgeRow).top);
          expect(rect(badgeRow).left).toBeGreaterThan(rect(tile).left);
          expect(rect(badgeRow).right).toBeLessThan(rect(tile).right);
          expect(rect(face).top - rect(badgeRow).bottom).toBeGreaterThanOrEqual(
            CLEAR_PX * 2,
          );
          expect(badgeRow.querySelector(".sys-room-clip")?.textContent).toBe(
            `Clipped ${badges.clipped}`,
          );
          expect(Boolean(badgeRow.querySelector(".sys-room-alert"))).toBe(
            badges.alert,
          );
          expect(tile.getAttribute("aria-label")).toContain(
            `clipped ${badges.clipped} times`,
          );
        }
        await page
          .getByRole("button", { name: "Devices", exact: true })
          .click();
        expect(openDevices).toHaveBeenCalledOnce();
      } finally {
        document.documentElement.style.fontSize = zoom;
      }
    },
  );

  for (const [width, height] of [
    [768, 1024],
    [800, 1000],
    [1024, 768],
    [1280, 800],
  ] as const) {
    for (const railOpen of [true, false]) {
      for (const count of [1, 2, 3, 4]) {
        it(`clears the avatar and its ring at ${width}x${height}, rail ${railOpen ? "open" : "closed"}, ${count} ${count === 1 ? "person" : "people"}`, async () => {
          const room = await render(width, height, {
            seat: "guest",
            phase: LIVE,
            viewerWidth: "desktop",
            defaultNotesOpen: railOpen,
            people: [...OTHERS.slice(0, count - 1), ME],
          });
          const cue = room.querySelector(".sys-room-devices");
          if (!cue) throw new Error("The own tile has no cue");
          const own = cue.closest(".sys-room-tile");
          if (!own) throw new Error("The cue sits outside a tile");
          const face = rect(own.querySelector(".sys-room-face") as Element);
          expect(face.top - rect(cue).bottom).toBeGreaterThanOrEqual(CLEAR_PX);
          const tiles = [...room.querySelectorAll(".sys-room-tile")];
          const inset = (tile: Element) =>
            rect(tile.querySelector(".sys-room-face") as Element).top -
            rect(tile).top;
          // The own tile's meter makes its foot taller, as on develop; the push is the same.
          const pushes = tiles.map(
            (tile) =>
              getComputedStyle(tile.querySelector(".sys-room-main") as Element)
                .marginBlockStart,
          );
          expect(pushes, "20 px on every tile").toEqual(
            pushes.map(() => "20px"),
          );
          expect(rect(cue).height).toBe(16);
          expect(
            new Set(
              tiles.filter((t) => t !== own).map((t) => Math.round(inset(t))),
            ).size,
            "the other avatars sit level",
          ).toBeLessThanOrEqual(1);
        });
      }
    }
  }

  it("leaves the host studio's avatars where develop put them", async () => {
    const room = await render(1024, 768, {
      seat: "host",
      phase: LIVE,
      embedded: true,
      people: [...OTHERS.slice(0, 2), { ...ME, you: false }],
    });
    expect(room.querySelector(".sys-room-devices")).toBeNull();
    for (const main of room.querySelectorAll(".sys-room-main")) {
      expect(getComputedStyle(main).marginBlockStart).toBe("0px");
    }
  });
});

describe("the labelled dock on a portrait phone", () => {
  const dock = (room: HTMLElement) =>
    rect(room.querySelector(".sys-dock") as Element).height;
  const people = [OTHERS[0] as RoomPerson, ME];

  for (const width of [320, 390, 700, 767]) {
    for (const seat of ["guest", "producer"] as const) {
      for (const [name, phase] of [
        ["waiting", { kind: "waiting", host: "Maya" }],
        ["live", LIVE],
        ["paused", { kind: "paused", clockSec: 60 }],
      ] as const) {
        it(`is 101 px for a ${seat} while ${name} at ${width}`, async () => {
          const room = await render(width, 844, {
            seat,
            phase,
            viewerWidth: "phone",
            people,
          });
          expect(dock(room)).toBeCloseTo(101, 0);
        });
      }
    }

    it(`stacks the saving line under a labelled Leave at ${width}`, async () => {
      const room = await render(width, 844, {
        seat: "guest",
        viewerWidth: "phone",
        phase: { kind: "saving", savedPeople: 0, totalPeople: 2, percent: 10 },
        device: { uploading: true },
        people,
      });
      const status = rect(room.querySelector(".sys-dock-status") as Element);
      const leave = rect(
        room.querySelector(".sys-dock-far .sys-dock-btn") as Element,
      );
      expect(status.top).toBeGreaterThanOrEqual(leave.bottom - 1);
      expect(
        room.querySelector(".sys-dock-far .sys-dock-label"),
      ).not.toBeNull();
      expect(dock(room)).toBeGreaterThan(101);
    });

    it(`stacks the Saved line above Done at ${width}`, async () => {
      const room = await render(width, 844, {
        seat: "guest",
        viewerWidth: "phone",
        phase: { kind: "saved" },
        onDone: noop,
        people,
      });
      const status = rect(room.querySelector(".sys-dock-status") as Element);
      const done = rect(room.querySelector(".sys-dock-done") as Element);
      expect(status.bottom).toBeLessThanOrEqual(done.top);
      expect(dock(room)).toBeCloseTo(101, 0);
    });
  }

  it("is as tall while saving at 767 as at 320", async () => {
    const heights: number[] = [];
    for (const width of [320, 767]) {
      const room = await render(width, 844, {
        seat: "guest",
        viewerWidth: "phone",
        phase: { kind: "saving", savedPeople: 0, totalPeople: 2, percent: 10 },
        device: { uploading: true },
        people,
      });
      heights.push(dock(room));
      root?.unmount();
      host?.remove();
    }
    expect(heights[1]).toBeCloseTo(heights[0] as number, 0);
  });
});

describe("the side dock on a landscape phone", () => {
  it.each([
    { seat: "guest", text: 100, first: "Mute" },
    { seat: "guest", text: 200, first: "Mute" },
    { seat: "producer", text: 200, first: "Comment" },
  ] as const)(
    "keeps every $seat action reachable at $text% text",
    async ({ seat, text, first }) => {
      const zoom = document.documentElement.style.fontSize;
      document.documentElement.style.fontSize = `${text}%`;
      try {
        const room = await render(568, 320, {
          seat,
          viewerWidth: "phone-landscape",
          phase: LIVE,
          people: [OTHERS[0] as RoomPerson, ME],
          page: true,
        });
        const dock = room.querySelector<HTMLElement>(".sys-dock")!;
        const group = page.getByRole("group", { name: "Recording controls" });
        const actions = [
          first,
          ...(seat === "guest" ? ["Comment"] : []),
          "Comments",
          "Leave room",
        ];
        expect(dock.scrollWidth).toBe(dock.clientWidth);
        (
          page.getByRole("heading", { level: 1 }).element() as HTMLElement
        ).focus();
        for (const name of actions) {
          const action = group.getByRole("button", { name, exact: true });
          await userEvent.tab();
          if (
            document.activeElement?.getAttribute("aria-label") === "Devices"
          ) {
            await userEvent.tab();
          }
          await expect.element(action).toHaveFocus();
          const button = action.element();
          const target = rect(button);
          const rail = rect(dock);
          expect(target.left).toBeGreaterThanOrEqual(rail.left);
          expect(target.right).toBeLessThanOrEqual(rail.right);
          expect(target.top).toBeGreaterThanOrEqual(rail.top);
          expect(target.bottom).toBeLessThanOrEqual(rail.bottom);
          const hit = document.elementFromPoint(
            target.left + target.width / 2,
            target.top + target.height / 2,
          );
          expect(hit?.closest("button")).toBe(button);
        }
      } finally {
        document.documentElement.style.fontSize = zoom;
      }
    },
  );

  it("wraps the saving status within the rail at 200% text", async () => {
    const zoom = document.documentElement.style.fontSize;
    document.documentElement.style.fontSize = "200%";
    try {
      const room = await render(568, 320, {
        seat: "guest",
        viewerWidth: "phone-landscape",
        phase: { kind: "saving", savedPeople: 0, totalPeople: 2, percent: 0 },
        device: { uploading: true },
        page: true,
      });
      const dock = room.querySelector<HTMLElement>(".sys-dock")!;
      const status = room.querySelector<HTMLElement>(".sys-dock-status")!;
      expect(status.textContent).toContain("keep this page open");
      expect(status.scrollWidth).toBe(status.clientWidth);
      expect(rect(status).left).toBeGreaterThanOrEqual(rect(dock).left);
      expect(rect(status).right).toBeLessThanOrEqual(rect(dock).right);
      const stage = room.querySelector(".sys-room-view-stage")!;
      expect(rect(stage).width).toBeGreaterThan(rect(dock).width);
    } finally {
      document.documentElement.style.fontSize = zoom;
    }
  });
});

// The saving line starts at or below the last dock button's bottom edge at every
// width: stacked by the container query up to 40rem (gap 28 px, dock 109.8 px), and
// by flex wrap above it (gap 3.2 px, dock 101 px). The heights are what guard it.
describe("the host studio's phone dock is labelled like the guest's", () => {
  const HOST: RoomPerson = {
    role: "host",
    person: { name: "Maya", colorIndex: 1 },
    you: true,
    presence: "live",
    connection: "good",
  };
  const phases = {
    waiting: { kind: "waiting", host: "Maya" },
    live: LIVE,
    saving: { kind: "saving", savedPeople: 0, totalPeople: 2, percent: 10 },
  } as const;
  const height = { waiting: 101, live: 101, saving: 101 } as const;

  for (const width of [320, 560, 650, 680, 700, 767]) {
    for (const name of ["waiting", "live", "saving"] as const) {
      it(`at ${width} while ${name}`, async () => {
        const room = await render(width, 844, {
          seat: "host",
          embedded: true,
          viewerWidth: "phone",
          phase: phases[name],
          people: [HOST, OTHERS[1] as RoomPerson],
          onStartTake: noop,
          onStopTake: noop,
          onMore: noop,
        });
        const dock = room.querySelector(".sys-dock") as Element;
        const buttons = [...dock.querySelectorAll("button")].filter(
          (b) => getComputedStyle(b).display !== "none",
        );
        const status = dock.querySelector(".sys-dock-status");
        const dockStyle = getComputedStyle(dock);
        const containerContentWidth =
          dock.clientWidth -
          Number.parseFloat(dockStyle.paddingLeft) -
          Number.parseFloat(dockStyle.paddingRight);
        const narrow = containerContentWidth <= 640;
        expect(narrow, "container query side").toBe(width <= 672);
        if (name === "saving") {
          expect(dock.getBoundingClientRect().height).toBeCloseTo(
            narrow ? 109.8 : 101,
            0,
          );
          const last = buttons[buttons.length - 1] as Element;
          const dockBox = rect(dock);
          const statusBox = rect(status as Element);
          expect(statusBox.top).toBeGreaterThanOrEqual(dockBox.top);
          expect(statusBox.bottom).toBeLessThanOrEqual(
            dockBox.bottom - Number.parseFloat(dockStyle.paddingBottom) + 0.5,
          );
          expect(
            statusBox.top >= rect(last).bottom,
            "saving line stacked under the button",
          ).toBe(true);
          return;
        }
        const WORDS: Record<string, string> = {
          Mute: "Mute",
          Unmute: "Unmute",
          Comment: "Comment",
          "Pause take": "Pause",
          "Stop take": "Stop",
          More: "More",
        };
        for (const button of buttons) {
          if (button.matches(".sys-dock-notes")) continue; // icon-only by design
          const label = button.getAttribute("aria-label") ?? "";
          if (!button.matches(".sys-record-btn")) {
            expect(label in WORDS, `${label} has an expected word`).toBe(true);
            expect((button.textContent ?? "").trim(), `${label} caption`).toBe(
              WORDS[label],
            );
          } else {
            expect(
              (button.nextElementSibling?.textContent ?? "").trim(),
              `${label} carries a word beside it`,
            ).toBeTruthy();
          }
        }
        const wrapped = width === 320 && name === "live";
        const WRAPPED_HEIGHT = 177;
        expect(dock.getBoundingClientRect().height).toBeCloseTo(
          wrapped ? WRAPPED_HEIGHT : height[name],
          0,
        );
        const [a, b] = buttons
          .slice(-2)
          .map((el) => el.getBoundingClientRect());
        if (wrapped) {
          expect((b as DOMRect).top).toBeGreaterThanOrEqual(
            (a as DOMRect).bottom,
          );
          return;
        }
        expect(
          (b as DOMRect).left - (a as DOMRect).right,
          "Comments to More",
        ).toBeCloseTo(narrow ? 16 : 24, 0);
      });
    }
  }
});

describe("the looking-in line on a portrait phone", () => {
  const four = [...OTHERS.slice(0, 3), ME];
  const LINE = "3 people with the producer link are looking in";

  for (const width of [320, 390]) {
    for (const seat of ["guest", "producer"] as const) {
      it(`sits under the header and clears the tiles, own cue and dock at ${width}, ${seat}, four people`, async () => {
        const room = await render(width, 844, {
          seat,
          phase: LIVE,
          viewerWidth: "phone",
          people: four,
          lookingIn: 3,
        });
        const line = room.querySelector(".sys-room-looking-in") as Element;
        const header = rect(room.querySelector("header") as Element);
        const first = rect(room.querySelector(".sys-room-tile") as Element);
        const dock = rect(room.querySelector(".sys-dock") as Element);
        const cue = rect(room.querySelector(".sys-room-devices") as Element);
        const box = rect(line);
        expect(line.textContent).toBe(LINE);
        expect(header.height).toBeCloseTo(44, 0);
        expect(box.top).toBeGreaterThanOrEqual(header.bottom);
        expect(box.bottom).toBeLessThanOrEqual(first.top);
        expect(box.bottom).toBeLessThanOrEqual(cue.top);
        expect(box.right).toBeLessThanOrEqual(width);
        expect(dock.bottom).toBeLessThanOrEqual(844 + 0.5);
        expect(dock.height).toBeCloseTo(101, 0);
        for (const tile of room.querySelectorAll(".sys-room-tile")) {
          expect(rect(tile).bottom).toBeLessThanOrEqual(dock.top + 0.5);
        }
      });
    }

    it(`moves the tiles down by its own height and one stage gap at ${width}`, async () => {
      const top = async (lookingIn: number) => {
        const room = await render(width, 844, {
          seat: "guest",
          phase: LIVE,
          viewerWidth: "phone",
          people: four,
          lookingIn,
        });
        const line = room.querySelector(".sys-room-looking-in");
        const stage = room.querySelector(".sys-room-view-stage") as Element;
        return {
          gap: Number.parseFloat(getComputedStyle(stage).rowGap),
          tile: rect(room.querySelector(".sys-room-tile") as Element).top,
          header: rect(room.querySelector("header") as Element).height,
          dock: rect(room.querySelector(".sys-dock") as Element).height,
          line: line ? rect(line).height : 0,
        };
      };
      const without = await top(0);
      root?.unmount();
      host?.remove();
      const withLine = await top(3);
      expect(withLine.header).toBe(without.header);
      expect(withLine.dock).toBe(without.dock);
      // Its own height plus the one stage gap that separates it from the tiles.
      expect(withLine.tile - without.tile).toBeCloseTo(
        withLine.line + withLine.gap,
        0,
      );
    });
  }
});

describe("the Declined state", () => {
  for (const [width, height, viewerWidth] of [
    [390, 844, "phone"],
    [1280, 800, "desktop"],
  ] as const) {
    for (const lookingIn of [0, 3]) {
      it(`dims the tiles at 40% in flow at ${width}, looking in ${lookingIn}`, async () => {
        const room = await render(width, height, {
          seat: "guest",
          phase: LIVE,
          viewerWidth,
          declined: { onJoin: noop },
          people: [OTHERS[0] as RoomPerson, ME],
          lookingIn,
        });
        const grid = room.querySelector(".sys-room-view-grid") as Element;
        const style = getComputedStyle(grid);
        expect(style.position).toBe("static");
        expect(style.opacity).toBe("0.4");
        const header = rect(room.querySelector("header") as Element);
        for (const tile of room.querySelectorAll(".sys-room-tile")) {
          expect(rect(tile).top).toBeGreaterThanOrEqual(header.bottom);
          expect(rect(tile).bottom).toBeLessThanOrEqual(height);
        }
        expect(room.querySelector(".sys-room-looking-in")).toBeNull();
        const line = room.querySelector(".sys-declined-looking-in");
        if (lookingIn > 0) {
          expect(getComputedStyle(line as Element).opacity).toBe("1");
        } else {
          expect(line).toBeNull();
        }
      });
    }
  }
});

describe("the looking-in line under the Declined bar", () => {
  const PRODUCER_LISTENER: RoomPerson = {
    role: "producer",
    person: { name: "Pat", colorIndex: 4 },
    presence: "live",
    connection: "good",
  };
  const sizes = [
    [320, 568, "phone"],
    [320, 380, "phone"],
    [667, 375, "phone-landscape"],
    [768, 1024, "desktop"],
    [1280, 380, "desktop"],
  ] as const;
  const declinedRoom = (
    seat: "guest" | "producer",
    width: number,
    height: number,
    viewerWidth: "phone" | "phone-landscape" | "desktop",
    lookingIn: number,
    phase: RoomPhase = LIVE,
  ) =>
    render(width, height, {
      seat,
      phase,
      viewerWidth,
      declined: { onJoin: noop },
      alerts: [{ kind: "mic-lost", onAction: noop }],
      people: [...OTHERS, ME, PRODUCER_LISTENER],
      defaultNotesOpen: viewerWidth === "desktop",
      lookingIn,
    });

  for (const seat of ["guest", "producer"] as const) {
    for (const [width, height, viewerWidth] of sizes) {
      const name = `a ${seat} at ${width}x${height}`;

      it(`keeps the body inert and out of the Tab order for ${name}`, async () => {
        const room = await declinedRoom(seat, width, height, viewerWidth, 3);
        const body = room.querySelector(".sys-room-view-body") as HTMLElement;
        expect(body).toHaveAttribute("inert");
        const button = room.querySelector(
          ".sys-declined-bar button",
        ) as HTMLElement;
        button.focus();
        for (let step = 0; step < 5; step += 1) {
          await userEvent.tab();
          expect(body.contains(document.activeElement)).toBe(false);
        }
        const stage = room.querySelector(".sys-room-view-stage") as Element;
        const grid = rect(room.querySelector(".sys-room-view-grid") as Element);
        const at = document.elementFromPoint(
          grid.left + grid.width / 2,
          Math.min(grid.top + grid.height / 2, height - 1),
        );
        expect(stage.contains(at), "the stage takes no pointer or wheel").toBe(
          false,
        );
      });
    }
  }

  const geometry = [
    [568, 320, "phone-landscape", 200],
    [414, 330, "phone-landscape", 175],
    [320, 568, "phone", 100],
    [390, 844, "phone", 100],
    [667, 375, "phone-landscape", 100],
    [768, 1024, "desktop", 100],
    [1280, 800, "desktop", 100],
  ] as const;
  const boxesOf = (room: HTMLElement) => ({
    header: rect(room.querySelector(".sys-room-view-header") as Element),
    dock: rect(room.querySelector(".sys-dock") as Element),
    bar: rect(room.querySelector(".sys-declined-bar") as Element),
    tiles: [...room.querySelectorAll(".sys-room-tile")].map(rect),
  });
  const same = (a: DOMRect, b: DOMRect) =>
    ["left", "top", "width", "height"].every(
      (key) =>
        Math.abs(
          (a as unknown as Record<string, number>)[key] -
            (b as unknown as Record<string, number>)[key],
        ) <= 0.5,
    );

  for (const seat of ["guest", "producer"] as const) {
    for (const [width, height, viewerWidth, percent] of geometry) {
      it(`puts the line directly on top of the bar and leaves everything else where it was for a ${seat} at ${width}x${height}, ${percent}% text`, async () => {
        document.documentElement.style.fontSize = `${percent}%`;
        try {
          const without = boxesOf(
            await declinedRoom(seat, width, height, viewerWidth, 0),
          );
          root?.unmount();
          host?.remove();
          const room = await declinedRoom(seat, width, height, viewerWidth, 3);
          const line = room.querySelector(
            ".sys-declined-looking-in",
          ) as Element;
          expect(line.closest("[inert]")).toBeNull();
          const box = rect(line);
          const now = boxesOf(room);
          // The line covers the bar's own top rule: its bottom is the bar's
          // padding-box top, so no gap and no second rule shows between the
          // line's text and the bar's.
          const barEl = room.querySelector(".sys-declined-bar") as HTMLElement;
          expect(barEl.clientTop).toBe(1);
          expect(
            Math.abs(box.bottom - (now.bar.top + barEl.clientTop)),
          ).toBeLessThanOrEqual(0.5);
          expect(box.top).toBeLessThan(now.bar.top);
          expect(getComputedStyle(line).backgroundColor).toBe(
            getComputedStyle(barEl).backgroundColor,
          );
          expect(box.right).toBeLessThanOrEqual(width + 0.5);
          expect(same(now.header, without.header)).toBe(true);
          expect(same(now.dock, without.dock)).toBe(true);
          expect(same(now.bar, without.bar)).toBe(true);
          expect(now.tiles).toHaveLength(without.tiles.length);
          for (const [index, tile] of now.tiles.entries()) {
            expect(same(tile, without.tiles[index] as DOMRect)).toBe(true);
          }
          const join = rect(
            room.querySelector(".sys-declined-bar button") as Element,
          );
          const button = room.querySelector(
            ".sys-declined-bar button",
          ) as Element;
          for (const [x, y] of [
            [join.left + join.width / 2, join.top + join.height / 2],
            [join.left + 6, join.top + 6],
            [join.right - 6, join.top + 6],
            [join.left + 6, join.bottom - 6],
            [join.right - 6, join.bottom - 6],
          ] as const) {
            const hit = document.elementFromPoint(x, y);
            expect(hit === button || button.contains(hit)).toBe(true);
          }
          const hit = document.elementFromPoint(box.right - 1, box.bottom - 1);
          expect(hit === line || line.contains(hit)).toBe(true);
        } finally {
          document.documentElement.style.fontSize = "";
        }
      });
    }
  }

  const WAITING: RoomPhase = { kind: "waiting", host: "Maya" };
  for (const [width, height] of [
    [414, 330],
    [448, 300],
    [320, 400],
  ] as const) {
    for (const [label, seat, phase] of [
      ["guest held", "guest", LIVE],
      ["guest not held", "guest", WAITING],
      ["producer", "producer", LIVE],
    ] as const) {
      for (const lookers of [1, 99]) {
        it(`keeps the notice, safety copy and Join visible for a ${label} at ${width}x${height}, 200% text, ${lookers} looking in`, async () => {
          document.documentElement.style.fontSize = "200%";
          try {
            const room = await declinedRoom(
              seat,
              width,
              height,
              "phone-landscape",
              lookers,
              phase,
            );
            const bar = rect(
              room.querySelector(".sys-declined-bar") as Element,
            );
            const line = room.querySelector(
              ".sys-declined-looking-in",
            ) as Element;
            const box = rect(line);
            expect(box.top).toBeGreaterThanOrEqual(0);
            expect(box.bottom).toBeLessThanOrEqual(height);
            expect(line.closest("[inert]")).toBeNull();
            for (const selector of [
              ".sys-declined-text",
              ".sys-declined-bar button",
              ".sys-declined-bar > svg",
            ]) {
              const part = rect(room.querySelector(selector) as Element);
              expect(part.top, selector).toBeGreaterThanOrEqual(box.bottom);
              expect(part.bottom, selector).toBeLessThanOrEqual(height);
              expect(part.left, selector).toBeGreaterThanOrEqual(bar.left);
              expect(part.right, selector).toBeLessThanOrEqual(bar.right);
            }
            const button = room.querySelector(
              ".sys-declined-bar button",
            ) as Element;
            const join = rect(button);
            expect(join.width).toBeGreaterThanOrEqual(44);
            expect(join.height).toBeGreaterThanOrEqual(44);
            for (const [x, y] of [
              [join.left + join.width / 2, join.top + join.height / 2],
              [join.left + 6, join.top + 6],
              [join.right - 6, join.top + 6],
              [join.left + 6, join.bottom - 6],
              [join.right - 6, join.bottom - 6],
            ] as const) {
              const hit = document.elementFromPoint(x, y);
              expect(hit === button || button.contains(hit)).toBe(true);
            }
          } finally {
            document.documentElement.style.fontSize = "";
          }
        });
      }
    }
  }

  for (const width of [512, 528]) {
    for (const direction of ["ltr", "rtl"]) {
      it(`keeps the long notice reachable at ${width}x260, 200% text, ${direction}`, async () => {
        document.documentElement.style.fontSize = "200%";
        document.documentElement.dir = direction;
        try {
          const room = await declinedRoom(
            "guest",
            width,
            260,
            "phone-landscape",
            99,
          );
          const notice = room.querySelector(
            ".sys-declined-looking-in",
          ) as Element;
          expect(rect(notice).top).toBeGreaterThanOrEqual(0);
          expect(rect(notice).bottom).toBeLessThanOrEqual(260);
          const panel = room.querySelector(".sys-declined-panel") as Element;
          const join = room.querySelector(
            ".sys-declined-bar button",
          ) as Element;
          await expect.poll(() => document.activeElement).toBe(panel);
          const scrollBottom = panel.scrollHeight - panel.clientHeight;
          expect(scrollBottom).toBeGreaterThan(0);
          const reason = room.querySelector(".sys-declined-reason") as Element;
          const scrollEnd = () =>
            new Promise<void>((resolve) => {
              panel.addEventListener("scrollend", () => resolve(), {
                once: true,
              });
            });
          const atBottom = scrollEnd();
          await userEvent.keyboard("{End}");
          await atBottom;
          expect(panel.scrollTop).toBeCloseTo(scrollBottom, 0);
          expect(rect(reason).bottom).toBeLessThanOrEqual(260);
          expect(rect(join).bottom).toBeLessThanOrEqual(260);
          const atTop = scrollEnd();
          await userEvent.keyboard("{Home}");
          await atTop;
          expect(panel.scrollTop).toBe(0);
          expect(rect(notice).top).toBeGreaterThanOrEqual(0);
        } finally {
          document.documentElement.style.fontSize = "";
          document.documentElement.removeAttribute("dir");
        }
      });
    }
  }

  for (const [width, height] of [
    [390, 844],
    [320, 568],
  ] as const) {
    it(`draws the held bar's focus ring inside the bar when the line is there at ${width}x${height}`, async () => {
      const bareRoom = await declinedRoom("guest", width, height, "phone", 0);
      const bare = bareRoom.querySelector(".sys-declined-panel") as HTMLElement;
      await expect.poll(() => document.activeElement).toBe(bare);
      const was = getComputedStyle(bare);
      const bareRing = {
        style: was.outlineStyle,
        width: was.outlineWidth,
        offset: was.outlineOffset,
      };
      // With no line the bar keeps the shared focus ring: the token's width,
      // drawn the token's offset outside the bar.
      const token = (name: string) =>
        Number.parseFloat(
          getComputedStyle(document.documentElement).getPropertyValue(name),
        ) *
        Number.parseFloat(getComputedStyle(document.documentElement).fontSize);
      expect(bareRing.style).toBe("solid");
      expect(Number.parseFloat(bareRing.width)).toBeCloseTo(
        token("--focus-ring-width"),
        1,
      );
      expect(Number.parseFloat(bareRing.offset)).toBeCloseTo(
        token("--focus-ring-offset"),
        1,
      );
      root?.unmount();
      host?.remove();
      const room = await declinedRoom("guest", width, height, "phone", 1);
      const barEl = room.querySelector(".sys-declined-bar") as HTMLElement;
      const panel = room.querySelector(".sys-declined-panel") as HTMLElement;
      await expect.poll(() => document.activeElement).toBe(panel);
      const style = getComputedStyle(barEl);
      expect(style.outlineStyle).toBe("solid");
      const ringPx = Number.parseFloat(style.outlineWidth);
      expect(ringPx).toBeCloseTo(token("--focus-ring-width"), 1);
      const border = barEl.clientTop;
      expect(Number.parseFloat(style.outlineOffset)).toBeLessThanOrEqual(
        -(ringPx + border) + 0.01,
      );
      // The ring's top band lies inside the bar, below the line.
      const bar = rect(barEl);
      const line = rect(
        room.querySelector(".sys-declined-looking-in") as Element,
      );
      expect(line.bottom).toBeLessThanOrEqual(bar.top + border + 0.5);
      const text = rect(room.querySelector(".sys-declined-text") as Element);
      const button = rect(
        room.querySelector(".sys-declined-bar button") as Element,
      );
      const inner = bar.top + border + ringPx;
      expect(text.top).toBeGreaterThanOrEqual(inner - 0.5);
      expect(button.top).toBeGreaterThanOrEqual(inner - 0.5);
    });
  }

  it("keeps the alert slot, grid, listener row and rail inside the inert body", async () => {
    const room = await declinedRoom("guest", 1280, 800, "desktop", 2);
    const body = room.querySelector(".sys-room-view-body") as Element;
    for (const selector of [
      ".sys-room-view-stage",
      ".sys-room-view-alert",
      ".sys-room-view-grid",
      ".sys-room-listeners",
      ".sys-room-view-rail",
    ]) {
      const part = room.querySelector(selector);
      expect(part, selector).not.toBeNull();
      expect((part as Element).closest("[inert]"), selector).toBe(body);
    }
  });
});

describe("the looking-in line only adds its own row", () => {
  const PRODUCER = (name: string, colorIndex: number): RoomPerson => ({
    role: "producer",
    person: { name, colorIndex },
    presence: "live",
    connection: "good",
  });
  const HOST_ME: RoomPerson = {
    role: "host",
    person: { name: "Maya", colorIndex: 1 },
    you: true,
    presence: "live",
    connection: "good",
    level: 1,
    speaking: true,
  };
  const sizes = [
    [320, 568, "phone", false],
    [320, 440, "phone", false],
    [390, 844, "phone", false],
    [667, 375, "phone-landscape", false],
    [768, 1024, "desktop", true],
    [768, 1024, "desktop", false],
    [1280, 800, "desktop", false],
    [1280, 722, "desktop", false],
  ] as const;
  const phases: [string, RoomPhase][] = [
    ["waiting", { kind: "waiting", host: "Maya" }],
    ["live", LIVE],
    ["saving", { kind: "saving", savedPeople: 0, totalPeople: 2, percent: 10 }],
  ];
  const intersect = (a: DOMRect, b: DOMRect) =>
    a.left < b.right - 0.5 &&
    b.left < a.right - 0.5 &&
    a.top < b.bottom - 0.5 &&
    b.top < a.bottom - 0.5;
  const measure = (room: HTMLElement) => {
    const stage = room.querySelector(".sys-room-view-stage") as HTMLElement;
    const line = room.querySelector(".sys-room-looking-in");
    return {
      tiles: [...room.querySelectorAll(".sys-room-tile")].map(rect),
      listeners: [...room.querySelectorAll(".sys-room-listener-glyph")].map(
        rect,
      ),
      header: rect(room.querySelector(".sys-room-view-header") as Element),
      dock: rect(room.querySelector(".sys-dock") as Element),
      scroll: stage.scrollHeight,
      gap: Number.parseFloat(getComputedStyle(stage).rowGap),
      line: line ? rect(line).height : 0,
    };
  };
  const same = (a: DOMRect, b: DOMRect) => {
    expect(Math.abs(a.width - b.width)).toBeLessThanOrEqual(0.5);
    expect(Math.abs(a.height - b.height)).toBeLessThanOrEqual(0.5);
  };

  for (const percent of [100, 125, 150, 200]) {
    for (const seat of ["guest", "producer", "host"] as const) {
      for (const [width, height, viewerWidth, railOpen] of sizes) {
        it(`keeps every box its size and moves it down by at most the line for a ${seat} at ${width}x${height}, rail ${railOpen ? "open" : "closed"}, ${percent}% text`, async () => {
          document.documentElement.style.fontSize = `${percent}%`;
          try {
            for (const count of [1, 2, 4]) {
              for (const listenerCount of [0, 2]) {
                for (const [name, phase] of phases) {
                  const where = `${count} people, ${listenerCount} listeners, ${name}`;
                  const people = [
                    ...(seat === "host" ? [HOST_ME] : []),
                    ...OTHERS.slice(0, count - 1),
                    ...(seat === "host" ? [] : [ME]),
                    ...[PRODUCER("Pat", 4), PRODUCER("Quin", 5)].slice(
                      0,
                      listenerCount,
                    ),
                  ];
                  const props = {
                    seat,
                    phase,
                    viewerWidth,
                    defaultNotesOpen: railOpen,
                    embedded: seat === "host",
                    people,
                  } as const;
                  const without = measure(
                    await render(width, height, { ...props, lookingIn: 0 }),
                  );
                  root?.unmount();
                  host?.remove();
                  const withLine = measure(
                    await render(width, height, { ...props, lookingIn: 3 }),
                  );
                  root?.unmount();
                  host?.remove();
                  const lost = withLine.line + withLine.gap;
                  expect(withLine.line, where).toBeGreaterThan(0);
                  // (d) the header and the dock never move.
                  expect(withLine.header, where).toEqual(without.header);
                  expect(withLine.dock, where).toEqual(without.dock);
                  // (e) the stage scrolls by no more than the line and a gap.
                  expect(
                    withLine.scroll - without.scroll,
                    where,
                  ).toBeLessThanOrEqual(lost + 1);
                  for (const key of ["tiles", "listeners"] as const) {
                    expect(withLine[key], where).toHaveLength(
                      without[key].length,
                    );
                    for (const [index, box] of withLine[key].entries()) {
                      const was = without[key][index] as DOMRect;
                      // (a) the same size.
                      same(box, was);
                      // (b) down by between nothing and the line and a gap.
                      expect(box.top - was.top, where).toBeGreaterThanOrEqual(
                        -0.5,
                      );
                      expect(box.top - was.top, where).toBeLessThanOrEqual(
                        lost + 0.5,
                      );
                    }
                  }
                  // (c) nothing meets what it did not meet without the line.
                  for (const [index, tile] of withLine.tiles.entries()) {
                    for (const [next, other] of withLine.tiles.entries()) {
                      if (next <= index) continue;
                      expect(
                        intersect(tile, other) &&
                          !intersect(
                            without.tiles[index] as DOMRect,
                            without.tiles[next] as DOMRect,
                          ),
                        where,
                      ).toBe(false);
                    }
                    for (const [next, avatar] of withLine.listeners.entries()) {
                      expect(
                        intersect(tile, avatar) &&
                          !intersect(
                            without.tiles[index] as DOMRect,
                            without.listeners[next] as DOMRect,
                          ),
                        where,
                      ).toBe(false);
                    }
                  }
                }
              }
            }
          } finally {
            document.documentElement.style.fontSize = "";
          }
        }, 120_000);
      }
    }
  }
});
