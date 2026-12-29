import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { page, userEvent } from "vitest/browser";
import {
  BAR_STATES,
  drawn,
  FOLLOWING,
  frames,
  hostBar,
  LEVELS,
  measureBar,
  renderPlayer,
  resetPage,
  SPEED_REASON,
  setLevel,
  settle,
  speed,
  spoken,
  sweepBar,
} from "../test/playerBarLayout";
import type { PlayerProps } from "./Player";
import { MAX_FIT_LEVEL } from "./useBarFit";

beforeEach(() => page.viewport(1400, 800));
afterEach(resetPage);

const q = (root: ParentNode, selector: string) => {
  const el = root.querySelector<HTMLElement>(selector);
  if (!el) throw new Error(`no ${selector}`);
  return el;
};
const byName = (root: ParentNode, name: string) =>
  [...root.querySelectorAll<HTMLButtonElement>("button")].find(
    (b) =>
      (b.getAttribute("aria-label") ?? spoken(b).trim()) === name &&
      b.getClientRects().length > 0,
  ) ?? null;
/** A phone's bar passes no speed, so it draws no speed button. */
const phone = (props: PlayerProps): PlayerProps => ({
  ...props,
  speed: undefined,
});

describe("Player bar fit", () => {
  it("keeps its controls apart, and gives up no more than it must (fine pointer)", async () => {
    const found = await sweepBar();
    expect(found.problems.slice(0, 40)).toEqual([]);
    expect(found.squeezed.slice(0, 40)).toEqual([]);
    expect(found.needless.slice(0, 40)).toEqual([]);
    expect(found.fitted).toBeGreaterThan(80);
  });

  it("shows no less as it widens from 600 to 900 px", async () => {
    const props = { ...BAR_STATES.followmixstale };
    props.speed = speed(1, SPEED_REASON);
    const { host, resize } = await renderPlayer(props, 600);
    let before = measureBar(host).kinds;
    for (let width = 608; width <= 900; width += 8) {
      await resize(width);
      const kinds = measureBar(host).kinds;
      expect(
        before.filter((kind) => !kinds.includes(kind)),
        `lost at ${width}`,
      ).toEqual([]);
      before = kinds;
    }
  });

  it("keeps a hear trigger at every fit level where A and B are not drawn", async () => {
    for (const props of [BAR_STATES.followerrstale, BAR_STATES.ratemixstale]) {
      const { host, resize } = await renderPlayer(props, 360);
      for (const [width, root] of [
        [300, 16],
        [420, 16],
        [360, 24],
        [360, 32],
        [720, 32],
      ] as const) {
        await resize(width, root);
        for (const level of LEVELS) {
          setLevel(host, level);
          expect(
            measureBar(host).problems.filter((p) =>
              /^(the hear menu has no trigger|hear options (is|has) )/.test(p),
            ),
            `level ${level} at ${width} px, ${root} px text`,
          ).toEqual([]);
        }
      }
      resetPage();
    }
  });

  it.each([true, false])(
    "gives up one more thing at each level, in order (speed button %s)",
    async (withSpeed) => {
      const props = {
        ...BAR_STATES.followmixstale,
        speed: withSpeed ? speed(1, SPEED_REASON) : undefined,
      };
      const { host } = await renderPlayer(props, 1400);
      const gives: [name: string, at: number, selector: string][] = [
        ["the total", 1, ".sys-player-time .sys-player-total"],
        ["Following detail", 2, ".sys-player-pill-detail"],
        ["pill text", 3, ".sys-player-pill-text"],
        ["skip buttons", 4, ".sys-player-skip"],
        ["cuts", 5, ".sys-player-cuts"],
        ["A/B words", 6, ".sys-player-ab-word"],
        [
          "speed",
          withSpeed ? 7 : Number.POSITIVE_INFINITY,
          ".sys-player-speed, .sys-player-speed-reason",
        ],
        ["hear chevron", withSpeed ? 8 : 7, ".sys-player-hear-more"],
        [
          "pills and status",
          8,
          ".sys-player-following, .sys-player-mix, .sys-player-status, .sys-pill-x",
        ],
        ["A/B", 9, ".sys-player-ab"],
        ["Comment", MAX_FIT_LEVEL, ".sys-player-comment"],
      ];
      for (const level of LEVELS) {
        setLevel(host, level);
        const gone = gives.filter(([, , selector]) => {
          const els = [...host.querySelectorAll(selector)];
          return (
            els.length > 0 &&
            els.every((el) => {
              const r = el.getBoundingClientRect();
              return r.width <= 1.5 || r.height <= 1.5;
            })
          );
        });
        // From level 9 the chevron returns in place of A and B.
        expect(
          gone.map(([name]) => name),
          `level ${level}`,
        ).toEqual(
          gives
            .filter(
              ([name, at]) =>
                at <= level && (name !== "hear chevron" || level < 9),
            )
            .map(([name]) => name),
        );
      }
      // What levels 4 and 5 hide keeps a home: the cuts keep their name and tooltip.
      setLevel(host, 5);
      const cuts = q(host, ".sys-player-cuts");
      expect(spoken(cuts)).toBe("−4 min 10 s");
      expect(cuts.dataset.tip).toBe("Length change from your cuts");
    },
  );

  it.each([
    [
      360,
      "followerrstale",
      16,
      ["A/B", "audio error", "play", "retry", "time"],
    ],
    [
      456,
      "guesterrhours",
      32,
      ["audio error", "comment", "play", "retry", "time"],
    ],
    [360, "guesterrhours", 32, ["play", "time"]],
    [360, "followerrstale", 32, ["hear options", "play", "time"]],
  ] as const)(
    "at %i px, %s at %i px text, shows exactly these",
    async (width, state, root, kinds) => {
      const { host } = await renderPlayer(BAR_STATES[state], width, root);
      expect(measureBar(host).kinds).toEqual(kinds);
    },
  );

  it("keeps what a narrow bar hides in the accessibility tree", async () => {
    const props = {
      ...BAR_STATES.followmixstale,
      speed: speed(1, SPEED_REASON),
    };
    const { host, resize } = await renderPlayer(props, 380);
    for (const [width, root] of [
      [380, 16],
      [360, 24],
    ] as const) {
      await resize(width, root);
      for (const name of [
        "Following Rosa",
        "Updating mix",
        "Mix out of date",
        "−4 min 10 s",
        SPEED_REASON,
      ])
        expect(spoken(host), `${name} at ${root}px`).toContain(name);
      expect(byName(host, "Hear options")).not.toBeNull();
      expect(drawn(host.querySelector(".sys-pill-x"))).toBe(false);
      expect(drawn(host.querySelector(".sys-player-speed"))).toBe(false);
    }
    resetPage();
    const error = await renderPlayer(BAR_STATES.followerrstale, 360, 32);
    expect(error.host.dataset.fit).toBe(String(MAX_FIT_LEVEL));
    for (const name of ["Following Rosa", "Mix out of date", "Audio error"])
      expect(spoken(error.host), name).toContain(name);
    expect(drawn(error.host.querySelector(".sys-player-retry"))).toBe(false);
    expect(drawn(error.host.querySelector(".sys-player-error-mark"))).toBe(
      true,
    );
  });

  it("keeps A and B while there is room, and Following marked, at 200% text", async () => {
    const { host, resize } = await renderPlayer(hostBar(), 640, 32);
    const ab = () => drawn(host.querySelector(".sys-player-ab"));
    expect(ab()).toBe(true);
    expect(byName(host, "Comment")).not.toBeNull();
    await resize(360);
    expect(ab()).toBe(false);
    expect(byName(host, "Comment")).toBeNull();
    expect(byName(host, "Hear options")).not.toBeNull();
    resetPage();
    const following = await renderPlayer(BAR_STATES.followcuts, 360, 32);
    expect(drawn(following.host.querySelector(".sys-player-follow-mark"))).toBe(
      true,
    );
    expect(spoken(following.host)).toContain("Following Rosa");
  });

  it("draws A and B as words when the bar has room again", async () => {
    const { host, resize } = await renderPlayer(hostBar(), 360, 32);
    for (const [width, root] of [
      [1280, 32],
      [600, 16],
    ] as const) {
      await resize(width, root);
      expect(Number(host.dataset.fit), `${width}`).toBeLessThanOrEqual(5);
      for (const word of host.querySelectorAll(".sys-player-ab-word"))
        expect(drawn(word), `${width}`).toBe(true);
    }
  });

  it("keeps A before B in right-to-left, in words and in letters", async () => {
    document.documentElement.dir = "rtl";
    const { host } = await renderPlayer(hostBar(), 1400);
    for (const level of [0, 6]) {
      setLevel(host, level);
      const [a, b] = [...host.querySelectorAll(".sys-player-ab button")].map(
        (el) => el.getBoundingClientRect(),
      );
      const bar = host.getBoundingClientRect();
      expect(a!.left, `level ${level}`).toBeGreaterThanOrEqual(b!.right - 0.5);
      expect(a!.right).toBeLessThanOrEqual(bar.right + 0.5);
      expect(b!.left).toBeGreaterThanOrEqual(bar.left - 0.5);
    }
  });
});

describe("Player bar focus", () => {
  it.each(["Back 15 seconds", "Stop following Rosa"])(
    "moves focus to Play when the fit hides the focused %s",
    async (name) => {
      const { host, resize } = await renderPlayer(
        BAR_STATES.followmixstale,
        1400,
      );
      const control = byName(host, name)!;
      control.focus();
      await resize(1320);
      expect(document.activeElement).toBe(control);
      await resize(380);
      expect(drawn(control)).toBe(false);
      await expect
        .poll(() => document.activeElement)
        .toBe(byName(host, "Play"));
    },
  );

  it("keeps Clear solo, with its focus, at every fit level", async () => {
    const { host, resize } = await renderPlayer(
      BAR_STATES.followsolomixstale,
      1400,
    );
    const clear = byName(host, "Clear solo")!;
    clear.focus();
    for (const width of [1320, 380, 300, 260]) {
      await resize(width);
      expect(drawn(clear), `at ${width}`).toBe(true);
      expect(document.activeElement, `at ${width}`).toBe(clear);
    }
    expect(host.dataset.fit).toBe(String(MAX_FIT_LEVEL));
  });

  it("shows the clipped Hear trigger on keyboard focus and gives it back", async () => {
    const { host } = await renderPlayer(phone(BAR_STATES.followcuts), 380);
    expect(host.dataset.fit).toMatch(/^[78]$/);
    const trigger = q(host, ".sys-player-hear-more");
    const edited = byName(host, "B Edited")!;
    const clip = () => getComputedStyle(trigger).clipPath;
    expect(clip()).toBe("inset(50%)");
    edited.focus();
    await userEvent.tab();
    expect(document.activeElement).toBe(trigger);
    expect(clip()).toBe("none");
    expect(getComputedStyle(trigger).outlineStyle).toBe("solid");
    await userEvent.keyboard("{Enter}");
    await expect
      .element(page.getByRole("menu", { name: "Hear" }))
      .toBeVisible();
    await userEvent.keyboard("{Escape}");
    await expect.poll(() => document.activeElement).toBe(trigger);
    await userEvent.tab({ shift: true });
    expect(document.activeElement).toBe(edited);
    expect(clip()).toBe("inset(50%)");
  });

  it.each(["visually hidden", "narrow and tall"])(
    "opens the Hear menu beside A and B with a %s chevron",
    async (shape) => {
      const { host } = await renderPlayer(phone(BAR_STATES.followcuts), 380);
      const chevron = q(host, ".sys-player-hear-more");
      // A height-only check would accept this box, whose foot is far below A and B.
      if (shape === "narrow and tall") chevron.style.blockSize = "80px";
      expect(chevron.getBoundingClientRect().width).toBeLessThanOrEqual(2);
      const group = q(host, ".sys-player-hear").getBoundingClientRect();
      await userEvent.click(byName(host, "B Edited")!, { button: "right" });
      await expect
        .element(page.getByRole("menu", { name: "Hear" }))
        .toBeVisible();
      await frames();
      const menu = q(document, '[role="menu"]').getBoundingClientRect();
      expect(Math.abs(menu.top - group.bottom)).toBeLessThan(8);
      expect(menu.left).toBeLessThan(group.right);
      expect(menu.right).toBeGreaterThan(group.left);
    },
  );

  it.each([
    [360, 16],
    [820, 32],
  ])(
    "opens and commits Go to time at %i px, %i px text, with no ResizeObserver loop",
    async (width, root) => {
      const loops: string[] = [];
      const record = (event: ErrorEvent) => {
        if (event.message.startsWith("ResizeObserver loop"))
          loops.push(event.message);
      };
      window.addEventListener("error", record);
      const { host } = await renderPlayer(
        hostBar({ onSeekTo: () => {}, onExpand: undefined }),
        width,
        root,
      );
      for (const round of [0, 1]) {
        await userEvent.click(q(host, ".sys-player-time"));
        await settle();
        expect(document.activeElement).toBe(q(host, "input"));
        if (round === 0) await userEvent.keyboard("12m4s{Enter}");
        else await userEvent.keyboard("{Escape}");
        await settle();
        expect(host.querySelector("input")).toBeNull();
      }
      window.removeEventListener("error", record);
      expect(loops).toEqual([]);
    },
  );
});

describe("Player in a short frame", () => {
  const fold = async () => {
    document.documentElement.dataset.frameShort = "";
    await settle();
  };

  it("removes the skips, A and B, Stop following, speed and a host's Comment", async () => {
    const props = {
      ...BAR_STATES.followmixstale,
      speed: speed(1, SPEED_REASON),
    };
    const { host } = await renderPlayer(props, 1400);
    const names = [
      "Back 15 seconds",
      "Forward 15 seconds",
      "Original",
      "Edited",
      "Comment",
      "Stop following Rosa",
    ];
    for (const name of names) expect(byName(host, name), name).not.toBeNull();
    await fold();
    for (const name of names) expect(byName(host, name), name).toBeNull();
    expect(byName(host, "Hear options")).not.toBeNull();
    expect(drawn(host.querySelector(".sys-player-speed"))).toBe(false);
    // The pills, cuts, status and speed reason take no room but keep their names.
    for (const name of [
      "Following Rosa",
      "Updating mix",
      "Mix out of date",
      "−4 min 10 s",
      SPEED_REASON,
    ])
      expect(spoken(host), name).toContain(name);
    for (const selector of [
      ".sys-player-following",
      ".sys-player-mix",
      ".sys-player-status",
      ".sys-player-cuts",
      ".sys-player-speed-reason",
    ])
      expect(
        q(host, selector).getBoundingClientRect().width,
        selector,
      ).toBeLessThanOrEqual(2);
    expect(q(host, ".sys-player").offsetHeight).toBeLessThanOrEqual(45);
  });

  it("keeps the audio error and Retry, and Comment for a guest on the phone shell", async () => {
    for (const state of ["followerrstale", "guesterr"] as const) {
      const { host } = await renderPlayer(BAR_STATES[state], 1400);
      document.documentElement.dataset.shell = "phone";
      await fold();
      expect(drawn(host.querySelector('[data-tip="Audio error"]'))).toBe(true);
      expect(drawn(byName(host, "Retry"))).toBe(true);
      expect(drawn(byName(host, "Comment"))).toBe(state === "guesterr");
      delete document.documentElement.dataset.shell;
      await settle();
      expect(byName(host, "Comment")).toBeNull();
      resetPage();
    }
  });

  it("draws the hear chevron at level 7, where an open frame clips it", async () => {
    const { host } = await renderPlayer(phone(BAR_STATES.followcuts), 400);
    const more = q(host, ".sys-player-hear-more");
    setLevel(host, 7);
    expect(more.getBoundingClientRect().width).toBeLessThanOrEqual(2);
    document.documentElement.dataset.frameShort = "";
    expect(more.getBoundingClientRect().width).toBeGreaterThan(20);
  });
});

describe("Player expanded and dock", () => {
  it("stretches the expanded card and keeps the bar's removed controls", async () => {
    await page.viewport(360, 800);
    document.documentElement.dataset.frameShort = "";
    const { host } = await renderPlayer(
      hostBar({ form: "expanded", following: FOLLOWING }),
      360,
    );
    const card = host.getBoundingClientRect();
    const collapse = byName(host, "Collapse player")!.getBoundingClientRect();
    const chapter = [...host.querySelectorAll("button")].find((b) =>
      b.textContent?.includes("The long way round"),
    )!;
    expect(card.right - collapse.right).toBeLessThan(24);
    expect(chapter.getBoundingClientRect().width).toBeGreaterThan(
      card.width - 48,
    );
    for (const name of [
      "Back 15 seconds",
      "Forward 15 seconds",
      "Original",
      "Edited",
      "Comment",
    ])
      expect(drawn(byName(host, name)), name).toBe(true);
  });

  it("wraps the followed speed reason at 200% text", async () => {
    const name = "Rosalind-Margaret";
    const reason = `Following ${name}. Speed follows them.`;
    const { host } = await renderPlayer(
      hostBar({
        form: "expanded",
        following: { ...FOLLOWING, name },
        speed: speed(1, reason),
      }),
      360,
      32,
    );
    const el = q(host, ".sys-player-speed-reason");
    expect(el.textContent).toBe(reason);
    expect(el.scrollWidth).toBeLessThanOrEqual(el.clientWidth);
    expect(drawn(host.querySelector(".sys-player-following"))).toBe(true);
  });

  it("keeps the audio error pill and Retry clear of Play and the skips", async () => {
    const props = hostBar({
      cuts: undefined,
      state: "error",
      status: "No mix yet",
    });
    const { host, resize } = await renderPlayer(props, 801);
    for (const width of [801, 896, 960, 961]) {
      await resize(width);
      const centre = q(host, ".sys-player-center").getBoundingClientRect();
      const clashes = [...q(host, ".sys-player-right").children].filter(
        (el) => {
          const r = el.getBoundingClientRect();
          return (
            r.width > 1 &&
            r.left < centre.right &&
            r.right > centre.left &&
            r.top < centre.bottom &&
            r.bottom > centre.top
          );
        },
      );
      expect(clashes, `at ${width}`).toEqual([]);
      expect(spoken(host)).toContain("No mix yet");
      expect(drawn(byName(host, "Retry"))).toBe(true);
    }
  });

  it("keeps the dock's status pill and transport at 801 to 960 px", async () => {
    for (const width of [801, 960]) {
      await page.viewport(width, 400);
      const { host } = await renderPlayer(
        hostBar({ form: "dock", state: "error", status: "No mix yet" }),
        width,
      );
      for (const name of [
        "Retry",
        "Back 15 seconds",
        "Play",
        "Forward 15 seconds",
      ])
        expect(drawn(byName(host, name)), `${name} at ${width}`).toBe(true);
      expect(drawn(host.querySelector(".sys-player-pill-text"))).toBe(true);
      resetPage();
    }
  });

  it("separates the two pill ✕ targets in the bar", async () => {
    const { host } = await renderPlayer(BAR_STATES.followsolomixstale, 1280);
    const a = byName(host, "Stop following Rosa")!.getBoundingClientRect();
    const b = byName(host, "Clear solo")!.getBoundingClientRect();
    expect(
      Math.abs(a.left + a.width / 2 - b.left - b.width / 2),
    ).toBeGreaterThanOrEqual(44);
  });
});
