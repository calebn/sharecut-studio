import { expect, type Page, test } from "@playwright/test";
import { e2eProjectPath } from "./env";
import {
  createRelocatedE2eProject,
  removeRelocatedE2eProject,
} from "./liveProject";
import { switchE2eProject } from "./shareableProject";
import { openProject, phone } from "./stageNav";
import {
  openScript,
  SCRIPT_SELECTED,
  SCRIPT_WORD,
  servePendingEditsCleared,
} from "./transcriptEdit";

type Box = {
  key: string;
  left: number;
  right: number;
  top: number;
  bottom: number;
};
type Line = { words: Box[]; at: number; last: boolean };
type Geometry = {
  lines: Line[];
  body: Box;
  controls: Box[];
  width: number;
};

let projectPath: string;
let workspaceDir: string;

test.beforeEach(async () => {
  const fixture = createRelocatedE2eProject("sharecut-e2e-tap-snap-");
  projectPath = fixture.projectPath;
  workspaceDir = fixture.workspaceDir;
  await switchE2eProject(projectPath);
});

test.afterEach(async () => {
  await switchE2eProject(e2eProjectPath);
  if (workspaceDir) removeRelocatedE2eProject(workspaceDir);
});

async function setRoot(page: Page, px: number) {
  await page.evaluate((size) => {
    document.documentElement.style.fontSize = `${size}px`;
  }, px);
  await expect(page.locator("html")).toHaveCSS("font-size", `${px}px`);
}

async function geometryOnce(page: Page): Promise<Geometry> {
  return page.evaluate(
    ({ wordSelector }) => {
      const box = (el: Element, key: string): Box => {
        const r = el.getBoundingClientRect();
        return {
          key,
          left: r.left,
          right: r.right,
          top: r.top,
          bottom: r.bottom,
        };
      };
      const body = document.querySelector(".sys-script-body") as HTMLElement;
      const turns = [...body.querySelectorAll(".sys-script-turn")];
      const lines: Line[] = [];
      turns.forEach((turn) => {
        const own: Line[] = [];
        for (const el of turn.querySelectorAll(wordSelector)) {
          const word = box(el, el.getAttribute("data-word-key") ?? "");
          const line = own.at(-1);
          if (line && Math.abs(line.words[0].top - word.top) < 4) {
            line.words.push(word);
          } else {
            own.push({ words: [word], at: own.length, last: false });
          }
        }
        if (own.length > 0) own[own.length - 1].last = true;
        lines.push(...own);
      });
      const controls = [
        ...document.querySelectorAll(
          "button:not(.sys-script-word), a, input, textarea, .sys-handle, .sys-script-margin",
        ),
      ].map((el) => box(el, ""));
      return {
        lines,
        body: box(body, "body"),
        controls,
        width: window.innerWidth,
      };
    },
    { wordSelector: SCRIPT_WORD },
  );
}

async function stableGeometry(page: Page): Promise<Geometry> {
  let previous = "";
  let latest = await geometryOnce(page);
  await expect
    .poll(async () => {
      const text = JSON.stringify(latest);
      const same = text === previous;
      previous = text;
      latest = await geometryOnce(page);
      return same;
    })
    .toBe(true);
  return latest;
}

async function scrollTurnEndIntoView(page: Page, turn: number) {
  await page.evaluate((at) => {
    const turns = document.querySelectorAll(".sys-script-turn");
    const words = turns[at].querySelectorAll(".sys-script-word");
    words[words.length - 1].scrollIntoView({ block: "center" });
  }, turn);
}

type Point = { x: number; y: number };

function controlDistance(geometry: Geometry, at: Point) {
  return Math.min(
    ...geometry.controls.map((control) =>
      Math.hypot(
        Math.max(control.left - at.x, 0, at.x - control.right),
        Math.max(control.top - at.y, 0, at.y - control.bottom),
      ),
    ),
  );
}

function clearProblems(geometry: Geometry, at: Point, gap = 12): string[] {
  const problems: string[] = [];
  if (at.x <= 0 || at.x >= geometry.width) problems.push("off the screen");
  if (at.y <= geometry.body.top || at.y >= geometry.body.bottom) {
    problems.push("outside the Script");
  }
  for (const line of geometry.lines) {
    for (const word of line.words) {
      if (
        at.x >= word.left &&
        at.x <= word.right &&
        at.y >= word.top &&
        at.y <= word.bottom
      ) {
        problems.push(`inside ${word.key}`);
      }
    }
  }
  if (controlDistance(geometry, at) < gap) {
    problems.push(`within ${gap} px of a control`);
  }
  return problems;
}

type Plan = { at: Point; key: string };
type Kind = "gutter" | "lineEnd" | "below" | "farEnd";

function outside(low: number, high: number, at: number) {
  return at < low ? low - at : at > high ? at - high : 0;
}

function wordWithinCaps(geometry: Geometry, root: number, at: Point) {
  return geometry.lines.some((line) =>
    line.words.some(
      (word) =>
        outside(word.left, word.right, at.x) <= 0.75 * root &&
        outside(word.top, word.bottom, at.y) <= root,
    ),
  );
}

function visibleLines(geometry: Geometry, root: number) {
  return geometry.lines.filter(
    (line) =>
      line.words[0].top > geometry.body.top &&
      line.words[0].bottom + 0.9 * root < geometry.body.bottom,
  );
}

function plan(geometry: Geometry, root: number, kind: Kind): Plan {
  const visible = visibleLines(geometry, root);
  const mid = (box: Box) => (box.top + box.bottom) / 2;
  const tails = visible.map((line) => line.words[line.words.length - 1]);
  const ends = visible
    .filter((line) => line.last)
    .flatMap((line) =>
      line.words.map((word) => ({
        x: (word.left + word.right) / 2,
        bottom: line.words[0].bottom,
        key: word.key,
      })),
    );
  const candidates: Plan[] = {
    gutter: visible
      .filter((line) => line.at > 0)
      .map((line) => ({
        at: { x: line.words[0].left - 0.5 * root, y: mid(line.words[0]) },
        key: line.words[0].key,
      })),
    lineEnd: tails.map((tail) => ({
      at: { x: tail.right + 0.5 * root, y: mid(tail) },
      key: tail.key,
    })),
    below: ends.map(({ x, bottom, key }) => ({
      at: { x, y: bottom + 0.875 * root },
      key,
    })),
    farEnd: tails.map((tail) => ({
      at: { x: tail.right + 0.75 * root + 2, y: mid(tail) },
      key: tail.key,
    })),
  }[kind];
  const found = candidates
    .filter(
      ({ at }) =>
        clearProblems(geometry, at).length === 0 &&
        (kind !== "farEnd" || !wordWithinCaps(geometry, root, at)),
    )
    .sort(
      (a, b) =>
        controlDistance(geometry, b.at) - controlDistance(geometry, a.at),
    )[0];
  if (!found) throw new Error(`no ${kind} tap point clear of every control`);
  return found;
}

async function clearSelection(page: Page) {
  await page.keyboard.press("Escape");
  await expect(page.locator(SCRIPT_SELECTED)).toHaveCount(0);
}

async function settled<T>(
  page: Page,
  read: (geometry: Geometry) => T,
): Promise<T> {
  const turns = await page.locator(".sys-script-turn").count();
  const reasons: string[] = [];
  for (let at = turns - 1; at >= 0; at -= 1) {
    await scrollTurnEndIntoView(page, at);
    try {
      return read(await stableGeometry(page));
    } catch (error) {
      reasons.push(
        `turn ${at}: ${error instanceof Error ? error.message : String(error)}`,
      );
    }
  }
  throw new Error(`no turn gave a tap point:\n${reasons.join("\n")}`);
}

async function watchSelected(page: Page) {
  await page.evaluate(() => {
    const seen: string[] = [];
    (window as unknown as { __tapSeen: string[] }).__tapSeen = seen;
    new MutationObserver((records) => {
      for (const record of records) {
        const el = record.target as Element;
        if (el.hasAttribute("data-selected")) {
          seen.push(el.getAttribute("data-word-key") ?? "");
        }
      }
    }).observe(document.body, {
      subtree: true,
      attributes: true,
      attributeFilter: ["data-selected"],
    });
  });
}

const seenSelected = (page: Page) =>
  page.evaluate(() => (window as unknown as { __tapSeen: string[] }).__tapSeen);

async function expectSelected(page: Page, key: string) {
  await expect(page.locator(SCRIPT_SELECTED)).toHaveCount(1);
  await expect(page.locator(SCRIPT_SELECTED)).toHaveAttribute(
    "data-word-key",
    key,
  );
}

function shortNeighbours(lines: Line[], root: number) {
  for (const line of lines) {
    for (let at = 0; at + 1 < line.words.length; at += 1) {
      const word = line.words[at];
      const next = line.words[at + 1];
      const gap = next.left - word.right;
      if (
        word.right - word.left < 1.6 * root &&
        gap >= 1 &&
        gap <= 0.4 * root &&
        next.right - next.left > 0.9 * root
      ) {
        return { word, next };
      }
    }
  }
  return null;
}

async function openPhoneScript(page: Page, root: number) {
  await servePendingEditsCleared(page);
  await openProject(page, projectPath);
  await phone.showText(page);
  await openScript(page);
  await setRoot(page, root);
}

const PHONES = [
  { width: 320, height: 640 },
  { width: 390, height: 844 },
];

for (const { width, height } of PHONES) {
  for (const root of [16, 24]) {
    test.describe(`Script tap snap at ${width}x${height}, ${root} px root`, () => {
      test.use({
        viewport: { width, height },
        hasTouch: true,
      });

      test("a touch tap on no word takes the nearest one, once", async ({
        page,
      }) => {
        await openPhoneScript(page, root);
        await watchSelected(page);
        for (const kind of ["gutter", "lineEnd", "below"] as const) {
          await clearSelection(page);
          await page.evaluate(() => {
            (window as unknown as { __tapSeen: string[] }).__tapSeen.length = 0;
          });
          const { at, key } = await settled(page, (g) => plan(g, root, kind));
          await page.touchscreen.tap(at.x, at.y);
          await expectSelected(page, key);
          expect(await seenSelected(page)).toEqual([key]);
          await expect(page.getByRole("dialog")).toHaveCount(0);
        }
      });

      test("a tap past the caps takes nothing, and a tap inside the neighbouring word still takes it", async ({
        page,
      }) => {
        await openPhoneScript(page, root);
        const { farEnd, beside, next } = await settled(page, (g) => {
          const farEnd = plan(g, root, "farEnd").at;
          const pair = shortNeighbours(visibleLines(g, root), root);
          if (!pair) throw new Error("no short word beside a neighbour");
          const beside: Point = {
            x: pair.word.right + 10,
            y: (pair.word.top + pair.word.bottom) / 2,
          };
          if (!(beside.x > pair.next.left && beside.x < pair.next.right)) {
            throw new Error(
              "the point beside the short word is not inside its neighbour",
            );
          }
          return { farEnd, beside, next: pair.next };
        });

        await watchSelected(page);
        await page.touchscreen.tap(farEnd.x, farEnd.y);
        await page.touchscreen.tap(beside.x, beside.y);
        await expectSelected(page, next.key);
        expect(await seenSelected(page)).toEqual([next.key]);
      });
    });
  }
}

test.describe("Script tap snap with a mouse at 1280", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("a click where a touch tap would snap takes nothing", async ({
    page,
  }) => {
    await servePendingEditsCleared(page);
    await openProject(page, projectPath);
    await openScript(page);
    await scrollTurnEndIntoView(page, 0);
    const g = await stableGeometry(page);
    const end = g.lines.find(
      (line) =>
        line.last &&
        line.words[0].top > g.body.top &&
        line.words[0].bottom + 20 < g.body.bottom,
    );
    if (!end) throw new Error("no visible turn end");
    const tail = end.words[end.words.length - 1];
    const lineEnd: Point = {
      x: tail.right + 8,
      y: (tail.top + tail.bottom) / 2,
    };
    expect(clearProblems(g, lineEnd)).toEqual([]);
    const fence = end.words[0];
    await watchSelected(page);
    await page.mouse.click(lineEnd.x, lineEnd.y);
    await page.mouse.click(
      (fence.left + fence.right) / 2,
      (fence.top + fence.bottom) / 2,
    );
    await expectSelected(page, fence.key);
    expect(await seenSelected(page)).toEqual([fence.key]);
  });
});
