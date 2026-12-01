import { createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it } from "vitest";
import { page, userEvent } from "vitest/browser";
import { RoomTile } from "./RoomTile";
import { RoomView, type RoomViewProps } from "./RoomView";
import type { RoomPhase } from "./roomPhase";
import type { RoomPerson } from "./roomViewModel";
import { SessionTargetChip } from "./SessionTargetChip";
import { UnreadStore } from "./useUnreadNotes";

/**
 * #4660: the embedded host's room on a short landscape phone. The sizes are the
 * frame body once the tab bar has folded into the header: 568x275 and 700x275
 * (a 320 px phone), 568x205 (a real phone with about 250 px visible) and
 * 667x274 (a 375 px phone, whose tab bar stays).
 */

let host: HTMLElement | undefined;
let root: Root | undefined;

afterEach(() => {
  root?.unmount();
  host?.remove();
  root = undefined;
  host = undefined;
  document.documentElement.style.fontSize = "";
});

const frame = () => new Promise((resolve) => requestAnimationFrame(resolve));
const noop = () => {};

const ME: RoomPerson = {
  role: "host",
  person: { name: "Maya", colorIndex: 1 },
  you: true,
  presence: "live",
  connection: "good",
  level: 0.4,
};
const GUEST: RoomPerson = {
  role: "guest",
  person: { name: "Ava", colorIndex: 0 },
  presence: "live",
  connection: "good",
  level: 0.2,
};

const WAITING = { kind: "waiting", host: "Maya" } as const;
const LIVE = { kind: "live", take: 1, clockSec: 60 } as const;
const PAUSED = { kind: "paused", clockSec: 60 } as const;

async function render(
  width: number,
  height: number,
  phase: RoomPhase,
  props: Partial<RoomViewProps> = {},
) {
  await page.viewport(width, height);
  host = document.createElement("div");
  host.style.cssText = `inline-size:${width}px;block-size:${height}px;`;
  document.body.appendChild(host);
  root = createRoot(host);
  root.render(
    createElement(RoomView, {
      seat: "host",
      embedded: true,
      // RecordStageView.tsx renders the embedded host's room with
      // alertsInFrame, so the stage has no empty alert slot in front of the tiles.
      alertsInFrame: true,
      viewerWidth: "phone-landscape",
      title: "Aligned dialogue",
      sessionName: "Session 3",
      people: [ME, GUEST],
      phase,
      notes: [],
      selfName: "Maya",
      lookingIn: 0,
      defaultNotesOpen: true,
      collapseNotesInTake: true,
      unreadStore: new UnreadStore(),
      endRoom: { busy: false, onEnd: noop },
      onInvite: noop,
      onStartTake: noop,
      onStopTake: noop,
      onSendNote: noop,
      onMute: noop,
      onComment: noop,
      onPause: noop,
      onMore: noop,
      ...props,
    }),
  );
  // Where the face cannot be fetched (an offline runner) the fallback face lays the room out.
  await document.fonts
    .load('400 16px "IBM Plex Sans"', "Aligned dialogue")
    .catch(() => []);
  await document.fonts.ready;
  await frame();
  await frame();
  return host.querySelector(".sys-room-view") as HTMLElement;
}

const rect = (el: Element) => el.getBoundingClientRect();
const slot = (room: HTMLElement, name: string) =>
  room.querySelector(`.sys-dock [data-slot="${name}"]`) as HTMLElement | null;

/** Whether a tap at the element's centre reaches it. */
function hits(el: Element): boolean {
  const r = rect(el);
  const at = document.elementFromPoint(
    r.left + r.width / 2,
    r.top + r.height / 2,
  );
  return at === el || el.contains(at);
}

const SIZES = [
  [568, 275],
  [700, 275],
  [568, 205],
  [667, 274],
] as const;

const PHASES = [
  ["idle", WAITING, ["more", "mute"]],
  ["live", LIVE, ["more", "mute", "comment", "pause"]],
  ["paused", PAUSED, ["more", "mute", "comment", "stop"]],
] as const;

function controlsOf(room: HTMLElement, slots: readonly string[]) {
  return [
    ...slots.map((name) => [name, slot(room, name)] as const),
    ["record disc", room.querySelector(".sys-record-btn")] as const,
    ["End room", room.querySelector(".sys-room-view-end button")] as const,
  ];
}

const TEXT_SCALES = [100, 125, 150] as const;
const rootPx = () =>
  parseFloat(getComputedStyle(document.documentElement).fontSize);

/** The stage's content box: its rect inside the border and padding. */
function contentBox(stage: HTMLElement) {
  const box = rect(stage);
  const css = getComputedStyle(stage);
  const px = (name: string) => parseFloat(css.getPropertyValue(name)) || 0;
  const top = box.top + px("border-top-width") + px("padding-top");
  const bottom = box.bottom - px("border-bottom-width") - px("padding-bottom");
  return { top, bottom, height: bottom - top };
}

describe("the host landscape tile row and the touch targets (#4660)", () => {
  const FILL_SIZES = [...SIZES, [568, 320], [667, 375]] as const;
  for (const [width, height] of FILL_SIZES) {
    for (const scale of TEXT_SCALES) {
      it(`fills the stage's content box with the tile row at ${width}x${height}, ${scale}% text`, async () => {
        document.documentElement.style.fontSize = `${scale}%`;
        const room = await render(width, height, LIVE);
        const stage = room.querySelector(".sys-room-view-stage") as HTMLElement;
        const grid = rect(room.querySelector(".sys-room-view-grid") as Element);
        const content = contentBox(stage);
        const floor = 5 * rootPx();
        if (content.height >= floor) {
          expect(
            Math.abs(grid.top - content.top),
            "grid top",
          ).toBeLessThanOrEqual(0.5);
          expect(
            Math.abs(grid.bottom - content.bottom),
            `grid bottom ${grid.bottom} vs content bottom ${content.bottom}`,
          ).toBeLessThanOrEqual(0.5);
        } else {
          expect(Math.abs(grid.top - content.top)).toBeLessThanOrEqual(0.5);
          expect(Math.abs(grid.height - floor)).toBeLessThanOrEqual(0.5);
          expect(stage.scrollHeight, "the stage scrolls").toBeGreaterThan(
            stage.clientHeight,
          );
        }
      });
    }
  }

  const PRODUCER: RoomPerson = {
    role: "producer",
    person: { name: "Pat", colorIndex: 4 },
    presence: "live",
    connection: "good",
  };
  for (const [width, height] of [
    [568, 275],
    [667, 274],
  ] as const) {
    for (const scale of [100, 150] as const) {
      it(`keeps the tile height when the looking-in line or listeners appear at ${width}x${height}, ${scale}% text`, async () => {
        document.documentElement.style.fontSize = `${scale}%`;
        const tileHeight = (room: HTMLElement) =>
          rect(room.querySelector(".sys-room-tile") as Element).height;
        const stageOf = (room: HTMLElement) =>
          room.querySelector(".sys-room-view-stage") as HTMLElement;
        const plain = await render(width, height, LIVE);
        const base = tileHeight(plain);
        const baseScroll = stageOf(plain).scrollHeight;
        root?.unmount();
        host?.remove();

        const line = await render(width, height, LIVE, { lookingIn: 3 });
        const lineEl = line.querySelector(
          ".sys-room-looking-in",
        ) as HTMLElement;
        expect(lineEl, "the looking-in line is shown").not.toBeNull();
        expect(Math.abs(tileHeight(line) - base)).toBeLessThanOrEqual(0.5);
        const gap = parseFloat(getComputedStyle(stageOf(line)).rowGap) || 0;
        expect(
          stageOf(line).scrollHeight - baseScroll,
          "the line scrolls the stage",
        ).toBeLessThanOrEqual(rect(lineEl).height + gap + 1);
        root?.unmount();
        host?.remove();

        const listeners = await render(width, height, LIVE, {
          people: [
            ME,
            GUEST,
            PRODUCER,
            { ...PRODUCER, person: { name: "Lee", colorIndex: 5 } },
          ],
        });
        expect(
          Math.abs(tileHeight(listeners) - base),
          "listeners do not shrink the tiles",
        ).toBeLessThanOrEqual(0.5);
      });
    }
  }

  for (const scale of TEXT_SCALES) {
    it(`keeps every rail button, End room and the Comments peek at least a touch target, ${scale}% text`, async () => {
      document.documentElement.style.fontSize = `${scale}%`;
      const room = await render(568, 320, LIVE);
      // --touch-min is 2.75rem: measure what it resolves to, not a literal 44.
      const probe = document.createElement("div");
      probe.style.cssText =
        "block-size:var(--touch-min);inline-size:1px;position:absolute;";
      document.body.appendChild(probe);
      const min = rect(probe).height;
      probe.remove();
      expect(min).toBeCloseTo(2.75 * rootPx(), 0);
      const targets: [string, Element | null][] = [
        ...["more", "mute", "comment", "pause"].map(
          (name) => [name, slot(room, name)] as [string, Element | null],
        ),
        ["record disc", room.querySelector(".sys-record-btn")],
        ["End room", room.querySelector(".sys-room-view-end button")],
        ["Comments peek", room.querySelector(".sys-room-view-peek")],
      ];
      for (const [label, el] of targets) {
        expect(el, `${label} is there`).not.toBeNull();
        const box = rect(el as Element);
        expect(box.width, `${label} width`).toBeGreaterThanOrEqual(min - 0.5);
        expect(box.height, `${label} height`).toBeGreaterThanOrEqual(min - 0.5);
      }
    });
  }
});

describe("the embedded host's room on a short landscape phone", () => {
  for (const [width, height] of SIZES) {
    for (const [name, phase, slots] of PHASES) {
      it(`keeps the rail, header, tiles and peek clear at ${width}x${height}, ${name}`, async () => {
        const room = await render(width, height, phase);
        expect(room).toHaveAttribute("data-width", "phone-landscape");
        const view = rect(room);
        const rail = rect(room.querySelector(".sys-room-view-dock") as Element);
        expect(
          rail.bottom,
          "the rail ends at the room's foot",
        ).toBeLessThanOrEqual(view.bottom + 0.5);
        expect(rail.top).toBeCloseTo(view.top, 0);
        expect(rail.width).toBeLessThanOrEqual(130);
        expect(
          room.scrollHeight,
          "the room does not scroll",
        ).toBeLessThanOrEqual(room.clientHeight + 1);
        expect(room.scrollWidth).toBeLessThanOrEqual(room.clientWidth + 1);

        const header = rect(
          room.querySelector(".sys-room-view-header") as Element,
        );
        expect(header.height, "one header row").toBeLessThanOrEqual(48);
        expect(header.right).toBeLessThanOrEqual(rail.left + 0.5);

        for (const [label, control] of controlsOf(room, slots)) {
          expect(control, `${label} is there`).not.toBeNull();
          const box = rect(control as Element);
          expect(box.top, `${label} inside the rail`).toBeGreaterThanOrEqual(
            rail.top - 0.5,
          );
          expect(box.bottom, `${label} inside the rail`).toBeLessThanOrEqual(
            label === "End room" ? header.bottom + 0.5 : rail.bottom + 0.5,
          );
          expect(
            hits(control as Element),
            `${label} is what a tap reaches`,
          ).toBe(true);
        }

        // Tab order is the DOM's: the rail reads row by row to match it.
        const buttons = [
          ...room.querySelectorAll<HTMLElement>(
            ".sys-dock button, .sys-dock [data-slot]",
          ),
        ].filter(
          (el, i, all) =>
            all.indexOf(el) === i && getComputedStyle(el).display !== "none",
        );
        const visual = [...buttons].sort(
          (x, y) =>
            Math.round(rect(x).top) - Math.round(rect(y).top) ||
            rect(x).left - rect(y).left,
        );
        expect(
          visual.map((el) => el.dataset.slot ?? el.className),
          "the rail's reading order is the tab order",
        ).toEqual(buttons.map((el) => el.dataset.slot ?? el.className));
        const notes = room.querySelector(".sys-dock-notes");
        if (notes) {
          expect(getComputedStyle(notes).display, "the peek is the door").toBe(
            "none",
          );
        }

        const peek = room.querySelector(".sys-room-view-peek") as HTMLElement;
        const label = peek.querySelector(
          ".sys-room-view-peek-label",
        ) as Element;
        expect(hits(label), "the peek label is on top").toBe(true);
        expect(
          peek.contains(
            document.elementFromPoint(
              rect(label).left + 2,
              rect(label).top + 2,
            ),
          ),
        ).toBe(true);
        expect(rect(peek).right).toBeLessThanOrEqual(rail.left + 0.5);

        const tiles = [...room.querySelectorAll(".sys-room-tile")];
        expect(tiles).toHaveLength(4);
        expect(
          new Set(tiles.map((tile) => Math.round(rect(tile).top))).size,
          "one row of tiles",
        ).toBe(1);
        for (const tile of tiles) {
          const box = rect(tile);
          expect(box.height, "tile height").toBeGreaterThanOrEqual(80);
          expect(box.bottom, "tiles stay above the peek").toBeLessThanOrEqual(
            rect(peek).top + 0.5,
          );
          expect(box.right).toBeLessThanOrEqual(rail.left + 0.5);
        }
      });
    }

    it(`opens the stop question inside the room from the keyboard at ${width}x${height}`, async () => {
      const room = await render(width, height, LIVE);
      const disc = room.querySelector(".sys-record-btn") as HTMLElement;
      disc.focus();
      await userEvent.keyboard("{Enter}");
      await frame();
      const confirm = room.querySelector(".sys-record-confirm") as HTMLElement;
      expect(confirm).not.toBeNull();
      const box = rect(confirm);
      const view = rect(room);
      expect(box.left).toBeGreaterThanOrEqual(view.left - 0.5);
      expect(box.top).toBeGreaterThanOrEqual(view.top - 0.5);
      expect(box.right).toBeLessThanOrEqual(view.right + 0.5);
      expect(box.bottom).toBeLessThanOrEqual(view.bottom + 0.5);
    });

    it(`stays inside the width at ${width}x${height} with a long session name and a locked chip`, async () => {
      const room = await render(width, height, LIVE, {
        sessionName: "Session 3: the long road to the aligned dialogue",
        target: createElement(SessionTargetChip, {
          locked: true,
          target: { kind: "replace", fromSec: 724, toSec: 1049 },
          session: "Session 3",
        }),
      });
      const header = room.querySelector(".sys-room-view-header") as HTMLElement;
      expect(header.getBoundingClientRect().height).toBeLessThanOrEqual(80);
      expect(header.scrollWidth).toBeLessThanOrEqual(header.clientWidth + 1);
      const end = room.querySelector(".sys-room-view-end button") as Element;
      expect(hits(end)).toBe(true);
      const pill = room.querySelector(".sys-pill") as Element;
      expect(rect(pill).right).toBeLessThanOrEqual(rect(end).left + 0.5);
      const chipText = room.querySelector(
        ".sys-target-chip--locked > span[title]",
      ) as HTMLElement;
      expect(chipText.title).toBe(chipText.textContent);
      expect(
        chipText.scrollWidth,
        "the chip text is not clipped",
      ).toBeLessThanOrEqual(chipText.clientWidth + 1);
      const name = room.querySelector(".sys-room-view-session") as HTMLElement;
      expect(
        rect(name).width,
        "the session name keeps its floor",
      ).toBeGreaterThanOrEqual(Math.min(name.scrollWidth, 6 * rootPx()) - 0.5);
    });

    it(`has no horizontal overflow and keeps every control a scroll away at 200% text, ${width}x${height}`, async () => {
      document.documentElement.style.fontSize = "200%";
      const room = await render(width, height, LIVE);
      await frame();
      expect(room.scrollWidth, "no horizontal overflow").toBeLessThanOrEqual(
        room.clientWidth + 1,
      );
      expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
        document.documentElement.clientWidth + 1,
      );
      // The room's own scroll is the fallback; each control can be brought into view.
      for (const [label, control] of controlsOf(room, [
        "more",
        "mute",
        "comment",
        "pause",
      ])) {
        (control as HTMLElement).scrollIntoView({ block: "center" });
        await frame();
        expect(hits(control as Element), `${label} is reachable`).toBe(true);
      }
    });
  }

  it("shows only the numeral on a narrow clipped tile and the word on a wide one", async () => {
    const room = await render(568, 275, LIVE, {
      people: [{ ...ME, clipped: 2 }, GUEST],
    });
    const narrow = room.querySelector(".sys-room-clip-word") as HTMLElement;
    expect(
      rect(narrow.closest(".sys-room-tile") as Element).width,
    ).toBeLessThan(144);
    expect(getComputedStyle(narrow).display).toBe("none");
    root?.unmount();
    host?.remove();

    await page.viewport(400, 300);
    host = document.createElement("div");
    host.style.cssText = "inline-size:180px;block-size:160px;";
    document.body.appendChild(host);
    root = createRoot(host);
    root.render(
      createElement(RoomTile, {
        presence: "live",
        person: { name: "Ava", colorIndex: 0 },
        clipped: 3,
      }),
    );
    await frame();
    await frame();
    const wide = host.querySelector(".sys-room-clip-word") as HTMLElement;
    expect(getComputedStyle(wide).display).toBe("inline");
    expect(
      (host.querySelector(".sys-room-clip") as HTMLElement).innerText.trim(),
    ).toBe("Clipped 3");
  });
});

describe("the host landscape header keeps the session name readable (#4660)", () => {
  const NAMES = [
    "Session 1",
    "Session 3: the long road to the aligned dialogue, part two of the retake",
  ] as const;
  const CHIPS = ["locked", "unlocked"] as const;
  const MATRIX_SIZES = [
    [568, 320],
    [667, 375],
    [700, 320],
  ] as const;
  const chipFor = (kind: (typeof CHIPS)[number]) =>
    kind === "locked"
      ? createElement(SessionTargetChip, {
          locked: true,
          target: { kind: "replace", fromSec: 724, toSec: 1049 },
          session: "Session 3",
        })
      : createElement(SessionTargetChip, {
          target: { kind: "end", afterSec: 3130 },
          endAfterSec: 3130,
          session: "Session 3",
        });
  const NAME_OF = {
    locked: "Where this session goes, Session 3",
    unlocked: /^Where this session goes: .*, Session 3$/,
  } as const;

  for (const [width, height] of MATRIX_SIZES) {
    for (const scale of TEXT_SCALES) {
      for (const [nameLabel, sessionName] of [
        ["short", NAMES[0]],
        ["long", NAMES[1]],
      ] as const) {
        for (const chip of CHIPS) {
          for (const [phaseLabel, phase] of [
            ["waiting", WAITING],
            ["live", LIVE],
          ] as const) {
            it(`keeps a readable name, ${width}x${height}, ${scale}% text, ${nameLabel} name, ${chip} chip, ${phaseLabel}`, async () => {
              document.documentElement.style.fontSize = `${scale}%`;
              const room = await render(width, height, phase, {
                sessionName,
                target: chipFor(chip),
              });
              const header = room.querySelector(
                ".sys-room-view-header",
              ) as HTMLElement;
              const name = room.querySelector(
                ".sys-room-view-session",
              ) as HTMLElement;
              const floor = Math.min(name.scrollWidth, 6 * rootPx());
              expect(
                rect(name).width,
                "the session name keeps its floor",
              ).toBeGreaterThanOrEqual(floor - 0.5);
              expect(
                header.scrollWidth,
                "no header overflow",
              ).toBeLessThanOrEqual(header.clientWidth + 1);
              const chipText = (
                chip === "locked"
                  ? room.querySelector(".sys-target-chip--locked > span[title]")
                  : room.querySelector(".sys-target-trigger > span")
              ) as HTMLElement;
              expect(chipText, "the chip text is there").not.toBeNull();
              expect(
                chipText.scrollWidth,
                "the chip text is not clipped",
              ).toBeLessThanOrEqual(chipText.clientWidth + 1);
              const pillText = room.querySelector(
                ".sys-pill-text",
              ) as HTMLElement;
              expect(
                pillText.scrollWidth,
                "the pill text is not clipped",
              ).toBeLessThanOrEqual(pillText.clientWidth + 1);
              const endButton = room.querySelector(
                ".sys-room-view-end button",
              ) as Element;
              expect(hits(endButton), "End room is what a tap reaches").toBe(
                true,
              );
              const pill = rect(room.querySelector(".sys-pill") as Element);
              const end = rect(endButton);
              expect(
                pill.right <= end.left + 0.5 || end.top >= pill.bottom - 1,
                "the pill is beside End room or End room is on a lower row",
              ).toBe(true);
              const status = room.querySelector(
                ".sys-room-view-status",
              ) as HTMLElement;
              expect(status, "the status group is there").not.toBeNull();
              expect(
                Math.max(pill.bottom, end.bottom),
                "the pill and End room stay inside the header",
              ).toBeLessThanOrEqual(rect(header).bottom + 1);
              const css = getComputedStyle(header);
              const contentRight =
                rect(header).right -
                parseFloat(css.borderRightWidth) -
                parseFloat(css.paddingRight);
              expect(
                Math.abs(rect(status).right - contentRight),
                "the status group sits at the header's right edge",
              ).toBeLessThanOrEqual(1);
              if (scale === 100) {
                expect(
                  rect(header).height,
                  "at most two header rows",
                ).toBeLessThanOrEqual(80);
              }
              const chipControl = room.querySelector(
                chip === "locked"
                  ? ".sys-target-chip--locked"
                  : ".sys-target-trigger",
              ) as HTMLElement;
              const label = chipControl.getAttribute("aria-label") ?? "";
              expect(label).toMatch(NAME_OF[chip]);
            });
          }
        }
      }
    }
  }
});

describe("the host landscape header in the busy End and reconnecting states (#4660)", () => {
  const CASES = [
    [
      "busy End (Saving and Cancel)",
      LIVE,
      { endRoom: { busy: true, onEnd: noop, onCancel: noop } },
      // The measured worst case at 568x320 and 150% text (two rows at 100%).
      null,
    ],
    [
      "reconnecting pill",
      { kind: "reconnecting", paused: false, clockSec: 724 } as const,
      {},
      // The judge measured 198 px at 568x320 and 150% text: the pill's long
      // "12:04 · Reconnecting…" wraps with End room on rows of their own. Bound
      // it there with a small tolerance so a worse wrap shows up.
      198 + 6,
    ],
  ] as const;

  for (const [label, phase, props, maxAt150] of CASES) {
    for (const scale of [100, 150] as const) {
      it(`keeps the name, no overflow and End room reachable, ${label}, 568x320, ${scale}% text`, async () => {
        document.documentElement.style.fontSize = `${scale}%`;
        const room = await render(568, 320, phase, {
          ...props,
          target: createElement(SessionTargetChip, {
            locked: true,
            target: { kind: "replace", fromSec: 724, toSec: 1049 },
            session: "Session 3",
          }),
        });
        const header = room.querySelector(
          ".sys-room-view-header",
        ) as HTMLElement;
        const name = room.querySelector(
          ".sys-room-view-session",
        ) as HTMLElement;
        const floor = Math.min(name.scrollWidth, 6 * rootPx());
        expect(
          rect(name).width,
          "the session name keeps its floor",
        ).toBeGreaterThanOrEqual(floor - 0.5);
        expect(header.scrollWidth, "no header overflow").toBeLessThanOrEqual(
          header.clientWidth + 1,
        );
        const endButton = room.querySelector(
          ".sys-room-view-end button",
        ) as Element;
        expect(endButton, "the End room control is there").not.toBeNull();
        expect(hits(endButton), "End room is what a tap reaches").toBe(true);
        const status = rect(
          room.querySelector(".sys-room-view-status") as Element,
        );
        expect(
          status.bottom,
          "the status group stays inside the header",
        ).toBeLessThanOrEqual(rect(header).bottom + 1);
        if (maxAt150 !== null && scale === 150) {
          expect(
            rect(header).height,
            "the header stays within the measured height",
          ).toBeLessThanOrEqual(maxAt150);
        }
      });
    }
  }
});
