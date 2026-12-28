import { expect, type Page, type Response, test } from "@playwright/test";
import { LONG_PRESS_MS } from "../src/hooks/gestureConstants";
import { editStakesKey } from "../src/utils/editStakes";
import { expectSurfaceAxeClean } from "./axe";
import { newFinger } from "./finger";
import {
  episodeName,
  NARROW_PHONE,
  press,
  SIZES,
  withGuestLinks,
  withGuestPage,
} from "./guestLink";
import {
  afterFrames,
  installProbes,
  openLanded,
  readProbes,
} from "./guestLoadingProbes";
import { setRootFontSize } from "./rootFontSize";
import { withShareableProject } from "./shareableProject";
import { openGuestShare } from "./shareNavigation";
import { openProject } from "./stageNav";
import { selectWord } from "./transcriptEdit";

const PLAYER = ".sys-player-host";
const UNDO = "There is nothing of yours to undo.";
const REDO = "There is nothing of yours to redo.";

function playerOf(page: Page) {
  return page.getByRole("group", { name: "Player" });
}

async function targetGeometry(page: Page, time = ".sys-player-time") {
  return page.locator(PLAYER).evaluate((bar, time) => {
    const selectors = [
      time,
      ".sys-play-btn",
      '.sys-player-history [aria-label="Undo"]',
      '.sys-player-history [aria-label="Redo"]',
      ".sys-player-comment",
    ];
    const outer = bar.getBoundingClientRect();
    const buttons = selectors.map((selector) => {
      const button = bar.querySelector(selector);
      const rect = button?.getBoundingClientRect();
      return button && rect ? { selector, button, rect } : null;
    });
    const misses: string[] = [];
    for (const [i, item] of buttons.entries()) {
      if (!item) {
        misses.push(selectors[i]!);
        continue;
      }
      const { rect, button, selector } = item;
      if (
        rect.width < 44 ||
        rect.height < 44 ||
        rect.left < outer.left - 0.25 ||
        rect.right > outer.right + 0.25 ||
        rect.top < outer.top - 0.25 ||
        rect.bottom > outer.bottom + 0.25 ||
        !button.contains(
          document.elementFromPoint(
            rect.x + rect.width / 2,
            rect.y + rect.height / 2,
          ),
        )
      )
        misses.push(selector);
      for (const other of buttons.slice(i + 1)) {
        if (!other) continue;
        const b = other.rect;
        if (
          Math.min(rect.right, b.right) - Math.max(rect.left, b.left) > 0.25 &&
          Math.min(rect.bottom, b.bottom) - Math.max(rect.top, b.top) > 0.25
        ) {
          misses.push(`${selector} overlaps ${other.selector}`);
        }
      }
    }
    return {
      misses,
      rows: new Set(
        buttons.map(
          (item) => item && Math.round(item.rect.y + item.rect.height / 2),
        ),
      ).size,
      targets: buttons.map(
        (item) => item && [item.selector, item.rect.width, item.rect.height],
      ),
    };
  }, time);
}

for (const size of [NARROW_PHONE, SIZES[0]]) {
  for (const touch of [false, true]) {
    for (const rootFont of [100, 150, 200]) {
      test(`the Editor Player fits one history pair at ${size.width}px, ${rootFont}% text, ${touch ? "touch" : "mouse"}`, async ({
        browser,
      }) => {
        await withGuestLinks(browser, async (links, host) => {
          const name = await episodeName(host, links.editor);
          await withGuestPage(
            browser,
            { ...size, touch },
            async (guest) => {
              await installProbes(guest);
              await guest.addInitScript((size) => {
                const setSize = () => {
                  const root = document.documentElement;
                  if (!root) return;
                  root.style.fontSize = `${size}%`;
                  observer.disconnect();
                };
                const observer = new MutationObserver(setSize);
                observer.observe(document, { childList: true });
                setSize();
              }, rootFont);
              await openLanded(guest, links.editor, name);
              await expect(guest.locator(".stage-frame--phone")).toBeVisible();
              const player = playerOf(guest);
              await expect(
                player.getByRole("button", { name: "Undo" }),
              ).toBeVisible();
              await expect(
                player.getByRole("button", { name: "Redo" }),
              ).toBeVisible();
              await expect(guest.locator(".sys-header-history")).toHaveCount(0);
              const report = await targetGeometry(guest);
              expect(report.misses, JSON.stringify(report.targets)).toEqual([]);
              expect(report.rows).toBe(1);
              const probes = await readProbes(guest);
              const playerShifts = probes.shifts.filter((entry) =>
                entry.sources.some((source) => source.inPlayer),
              );
              expect(playerShifts).toEqual([]);
              if (size.width === 390 && rootFont === 100 && touch) {
                await expectSurfaceAxeClean(guest, PLAYER);
              }
            },
            { visit: "returning" },
          );
        });
      });
    }
  }
}

for (const touch of [false, true]) {
  test(`the phone Editor can undo and redo from the Player by ${touch ? "touch" : "mouse"}`, async ({
    browser,
    browserName,
  }) => {
    await withGuestLinks(browser, async (links) => {
      await withGuestPage(
        browser,
        { ...NARROW_PHONE, touch },
        async (guest) => {
          await openGuestShare(guest, links.editor);
          const player = playerOf(guest);
          const undo = player.getByRole("button", { name: "Undo" });
          const redo = player.getByRole("button", { name: "Redo" });
          await expect(undo).toBeDisabled();
          await expect(undo).toHaveAttribute("data-tip", UNDO);
          await expect(redo).toBeDisabled();
          await expect(redo).toHaveAttribute("data-tip", REDO);
          const response = await guest.request.post(
            `/api/review/${links.editor}/daw/document/command`,
            {
              data: {
                type: "AddChapter",
                payload: { time: 4, title: "A phone edit" },
                client_id: "e2e-phone-player-history",
                client_seq: 1,
                role: "guest",
              },
            },
          );
          expect(response.ok(), await response.text()).toBe(true);
          const chapter = guest.getByLabel("Chapter A phone edit");
          await expect(chapter).toBeVisible();
          await expect(undo).toBeEnabled();
          await press(undo, touch);
          await expect(chapter).toHaveCount(0);
          await expect(redo).toBeEnabled();
          await press(redo, touch);
          await expect(chapter).toBeVisible();
          await afterFrames(guest);
          await expect(redo).toBeDisabled();
          await expect(redo).toHaveAttribute("data-tip", REDO);
          if (touch) {
            await guest.clock.install();
            const box = await undo.boundingBox();
            expect(box).toBeTruthy();
            const finger = await newFinger(guest.context(), guest, browserName);
            await finger.down({
              x: box!.x + box!.width / 2,
              y: box!.y + box!.height / 2,
            });
            await guest.clock.runFor(LONG_PRESS_MS);
            await finger.up();
          } else {
            await undo.click({ button: "right" });
          }
          await expect(
            guest.getByRole("dialog", { name: "History" }),
          ).toBeVisible();
          await expect(chapter).toBeAttached();
        },
        { visit: "returning" },
      );
    });
  });
}

test("a phone Editor edit shows its Undo tip above the Player", async ({
  browser,
}) => {
  await withGuestLinks(browser, async (links) => {
    await withGuestPage(
      browser,
      { ...NARROW_PHONE, touch: true },
      async (guest) => {
        await guest.addInitScript((key) => {
          localStorage.setItem(key, "1");
        }, editStakesKey(links.editor));
        await openGuestShare(guest, links.editor);
        const timeline = guest.getByRole("slider", {
          name: "Timeline position",
        });
        await timeline.focus();
        await guest.keyboard.press("ArrowRight");
        await guest
          .getByRole("button", {
            name: "Select reference clip at 00:00.000, 1m 0s",
          })
          .tap();
        await guest.keyboard.press("Control+k");
        const player = playerOf(guest);
        const tip = player
          .getByRole("note")
          .filter({ hasText: "Two-finger tap to undo" });
        await expect(tip).toBeVisible();
        for (const rootSize of [16, 32]) {
          await setRootFontSize(guest, rootSize);
          const bounds = await tip.boundingBox();
          const row = await player.boundingBox();
          expect(bounds).toBeTruthy();
          expect(row).toBeTruthy();
          expect(bounds!.y).toBeGreaterThanOrEqual(0);
          expect(bounds!.y + bounds!.height).toBeLessThanOrEqual(row!.y);
          expect(bounds!.x).toBeGreaterThanOrEqual(0);
          expect(bounds!.x + bounds!.width).toBeLessThanOrEqual(
            NARROW_PHONE.width,
          );
        }
        await tip.getByRole("button", { name: "Dismiss hint" }).tap();
        await expect(tip).toHaveCount(0);
      },
      { visit: "returning" },
    );
  });
});

const GO_TO_SIZES = [
  { name: "desktop mouse", width: 1280, height: 800, touch: false },
  { name: "desktop touch", width: 1280, height: 800, touch: true },
  { name: "iPad mouse", width: 820, height: 1180, touch: false },
  { name: "iPad touch", width: 820, height: 1180, touch: true },
] as const;

const BAD_TIME = "Type a time like 12:04, 12m4s or 754.";

async function layout(page: Page) {
  return page.evaluate(() => {
    const box = (selector: string) => {
      const rect = document.querySelector(selector)?.getBoundingClientRect();
      return rect ? [rect.x, rect.y, rect.width, rect.height] : null;
    };
    return {
      main: box("main"),
      player: box(".sys-player-host"),
      lane: box('[role="region"][aria-label="Timeline"]'),
      expanded: document.querySelectorAll(".sys-player--expanded").length,
    };
  });
}

for (const size of GO_TO_SIZES) {
  test(`the Editor types a time into the Player bar at ${size.name}`, async ({
    browser,
  }) => {
    await withGuestLinks(browser, async (links) => {
      await withGuestPage(
        browser,
        size,
        async (guest) => {
          await openGuestShare(guest, links.editor);
          const player = playerOf(guest);
          const time = player.locator(".sys-player-time");
          const now = player.locator(".sys-player-now");
          const field = player.getByRole("textbox", { name: "Go to time" });
          await expect(time).toHaveAccessibleName(/\. Go to time$/);
          await expect(
            guest.getByRole("button", { name: "Expand player" }),
          ).toBeHidden();
          const before = await layout(guest);

          await press(time, size.touch);
          await expect(field).toBeFocused();
          const open = await targetGeometry(guest, ".sys-player-time-input");
          if (size.touch) {
            expect(
              open.misses.filter((miss) =>
                miss.startsWith(".sys-player-time-input"),
              ),
              JSON.stringify(open.targets),
            ).toEqual([]);
          }
          await guest.keyboard.type("12s");
          await guest.keyboard.press("Enter");
          await expect(field).toHaveCount(0);
          await expect(now).toHaveText(/^0?0:12(\.0+)?$/);
          await expect(time).toBeFocused();
          expect(await layout(guest)).toEqual(before);

          await press(time, size.touch);
          await guest.keyboard.press("Control+a");
          await guest.keyboard.type("0:20");
          await guest.keyboard.press("Enter");
          await expect(now).toHaveText(/^0?0:20(\.0+)?$/);
          expect(await layout(guest)).toEqual(before);

          await press(time, size.touch);
          await guest.keyboard.press("Control+a");
          await guest.keyboard.type("99h");
          await guest.keyboard.press("Enter");
          const total = (
            await player.locator(".sys-player-total").textContent()
          )
            ?.replace(/^[\s/]+/, "")
            .trim();
          await expect(now).toHaveText(total ?? "");

          await press(time, size.touch);
          await guest.keyboard.type("1");
          await guest.keyboard.press("Escape");
          await expect(field).toHaveCount(0);
          await expect(now).toHaveText(total ?? "");
          await expect(time).toBeFocused();
          expect(await layout(guest)).toEqual(before);

          await press(time, size.touch);
          await guest.keyboard.press("Control+a");
          await guest.keyboard.type("abc");
          await guest.keyboard.press("Enter");
          await expect(field).toHaveAttribute("aria-invalid", "true");
          await expect(guest.getByText(BAD_TIME).first()).toBeVisible();
          expect((await layout(guest)).player).toEqual(before.player);
          await guest.keyboard.press("Escape");
          await expect(field).toHaveCount(0);
        },
        { visit: "returning" },
      );
    });
  });
}

test("typing J in the time field does not shuttle playback", async ({
  browser,
}) => {
  await withGuestLinks(browser, async (links) => {
    await withGuestPage(
      browser,
      GO_TO_SIZES[0],
      async (guest) => {
        await openGuestShare(guest, links.editor);
        const player = playerOf(guest);
        await player.getByRole("button", { name: "Play", exact: true }).click();
        await expect(
          player.getByRole("button", { name: "Pause" }),
        ).toBeVisible();
        await player.locator(".sys-player-time").click();
        const field = player.getByRole("textbox", { name: "Go to time" });
        await guest.keyboard.type("jjjkl");
        await expect(field).toHaveValue(/jjjkl$/);
        await expect(
          player.getByRole("button", { name: "Pause" }),
        ).toBeVisible();
      },
      { visit: "returning" },
    );
  });
});

test("a keyboard-only Editor goes to a time and lands back on the time button", async ({
  browser,
}) => {
  await withGuestLinks(browser, async (links) => {
    await withGuestPage(
      browser,
      GO_TO_SIZES[0],
      async (guest) => {
        await openGuestShare(guest, links.editor);
        const player = playerOf(guest);
        const time = player.locator(".sys-player-time");
        const untouched = await player.locator(".sys-player-now").textContent();
        await time.focus();
        await guest.keyboard.press("Enter");
        await expect(
          player.getByRole("textbox", { name: "Go to time" }),
        ).toBeFocused();
        await guest.keyboard.press("Enter");
        await expect(time).toBeFocused();
        await expect(player.locator(".sys-player-now")).toHaveText(
          untouched ?? "",
        );
        await guest.keyboard.press("Enter");
        await guest.keyboard.type("0:15");
        await guest.keyboard.press("Enter");
        await expect(player.locator(".sys-player-now")).toHaveText(
          /^0?0:15(\.0+)?$/,
        );
        await expect(time).toBeFocused();
      },
      { visit: "returning" },
    );
  });
});

test("at 768px and 24px root text the bar draws an Expand chevron that reaches the dropped skip buttons", async ({
  browser,
}) => {
  await withGuestLinks(browser, async (links) => {
    await withGuestPage(
      browser,
      { name: "iPad", width: 768, height: 1024, touch: true },
      async (guest) => {
        await openGuestShare(guest, links.editor);
        const player = playerOf(guest);
        const chevron = player.getByRole("button", { name: "Expand player" });
        await expect(chevron).toBeHidden();
        await setRootFontSize(guest, 24);
        await expect(
          player.getByRole("button", { name: /Go to time$/ }),
        ).toBeVisible();
        await expect(
          player.getByRole("button", { name: "Forward 15 seconds" }),
        ).toBeHidden();
        await expect(chevron).toBeVisible();
        const box = await chevron.boundingBox();
        expect(box!.width).toBeGreaterThanOrEqual(66 - 0.5);
        expect(box!.height).toBeGreaterThanOrEqual(66 - 0.5);
        await chevron.tap();
        const card = guest.locator(".sys-player--expanded");
        await expect(card).toBeVisible();
        await expect(
          card.getByRole("button", { name: "Forward 15 seconds" }),
        ).toBeVisible();
        await card.getByRole("button", { name: "Collapse player" }).tap();
        await expect(card).toHaveCount(0);
        await expect(chevron).toBeFocused();
      },
      { visit: "returning" },
    );
  });
});

test("on a phone the Editor taps the time to expand the card and types a time there", async ({
  browser,
}) => {
  await withGuestLinks(browser, async (links) => {
    await withGuestPage(
      browser,
      { ...NARROW_PHONE, touch: true },
      async (guest) => {
        await openGuestShare(guest, links.editor);
        await playerOf(guest)
          .getByRole("button", { name: /Expand player$/ })
          .tap();
        await expect(guest.locator(".sys-player--expanded")).toBeVisible();
        const card = guest.locator(".sys-player--expanded");
        await expect(card.locator(".sys-player-total")).toBeVisible();
        await card.getByRole("button", { name: /Go to time$/ }).tap();
        const field = card.getByRole("textbox", { name: "Go to time" });
        await expect(field).toBeFocused();
        await guest.keyboard.type("0:12");
        await guest.keyboard.press("Enter");
        await expect(card.locator(".sys-player-now")).toHaveText(
          /^0?0:12(\.0+)?$/,
        );
      },
      { visit: "returning" },
    );
  });
});

function isCommand(type: string) {
  return (response: Response) =>
    response.request().method() === "POST" &&
    response.url().includes("/api/document/command") &&
    response.request().postDataJSON()?.type === type;
}

test("the History sheet names each step in plain words and marks what Undo took back", async ({
  page,
}) => {
  await withShareableProject(async (projectPath) => {
    await openProject(page, projectPath);
    await selectWord(
      page,
      page
        .getByRole("region", { name: "Script" })
        .getByRole("button", { name: "uncle", exact: true })
        .first(),
    );
    const cut = page.waitForResponse(isCommand("EditSelectedRange"));
    await page
      .getByRole("toolbar", { name: /^(Selection|Edit) actions$/ })
      .getByRole("button", { name: "Cut", exact: true })
      .click();
    expect((await cut).status()).toBe(200);
    const muted = page.waitForResponse(isCommand("SetTrackMute"));
    await page.locator(".sys-track").first().hover();
    await page.getByRole("button", { name: "Mute reference" }).click();
    expect((await muted).status()).toBe(200);

    await page.locator('button[aria-label="Undo"]').first().click({
      button: "right",
    });
    const history = page.getByRole("dialog", { name: "History" });
    await expect(history).toBeVisible();
    await expect(history.locator(".history-label")).toHaveText([
      "Started the episode",
      'Cut "uncle"',
      "Muted track reference",
    ]);
    await expect(history.getByText("2 steps")).toBeVisible();
    await expect(history).not.toContainText(/render|pipeline:/i);
    await expect(history.locator("time").first()).toHaveAttribute(
      "data-tip",
      /20\d\d/,
    );
    await expect(history.locator('[aria-current="step"]')).toContainText(
      "Muted track reference",
    );
    await expect(history.getByText("Undone")).toHaveCount(0);
    await expect(
      page.locator('button[aria-label="Undo"]').first(),
    ).toHaveAttribute("data-tip", /^Undo Muted track reference/);

    const undone = page.waitForResponse(isCommand("UndoHistory"));
    await history.getByRole("button", { name: "Undo", exact: true }).click();
    expect((await undone).status()).toBe(200);
    const undoneRow = history.locator(".history-row--undone");
    await expect(undoneRow).toHaveCount(1);
    await expect(undoneRow).toContainText("Muted track reference");
    await expect(undoneRow).toContainText("Undone");
    await expect(history.locator('[aria-current="step"]')).toContainText(
      'Cut "uncle"',
    );
    await expect(history.getByText("You are here")).toHaveCount(1);
    await expectSurfaceAxeClean(page, '[role="dialog"]');
  });
});
