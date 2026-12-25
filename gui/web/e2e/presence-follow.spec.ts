import {
  type Browser,
  type BrowserContext,
  expect,
  type Page,
  test,
} from "@playwright/test";
import { expectPageAxeClean } from "./axe";
import { clickHTMLElement } from "./domClick";
import { e2eBaseURL } from "./env";
import {
  followCandidates,
  followDetail,
  followPill,
  followUntilPillVisible,
  openPeopleMenu,
  peopleButton,
  waitForFollowPill,
} from "./follow";
import { pinFixedLaneHeight } from "./laneHeight";
import { scrollTimelineBy } from "./scroll";
import { withShareableProject } from "./shareableProject";
import {
  createReviewShare,
  openGuestShare,
  openHostShare,
} from "./shareNavigation";
import {
  type Audition,
  goToStage,
  openPanel,
  phone,
  projectMenuButton,
  setAudition,
} from "./stageNav";
import { zoomTimelineIn } from "./timelineZoom";
import { trackHeaderButton } from "./trackHeader";
import { withBrowserPages, withTwoBrowserPages } from "./twoBrowserPages";

const AUDITION_NAMES: Record<Audition, string> = {
  mix: "Full mix",
  fx: "Without mix processing",
  raw: "Original",
};
const DESKTOP = { width: 1440, height: 900 };
const TABLET = { width: 820, height: 1180 };
const PHONE = { width: 390, height: 844 };
const WIDE_PHONE = { width: 600, height: 844 };
/** Matches the Storybook `recordMobileViewport` width. */
const NARROW_PHONE = { width: 360, height: 800 };
async function playerTimecode(page: Page): Promise<string> {
  const now = page.locator(".stage-frame-player .sys-player-now").first();
  return ((await now.textContent()) ?? "").trim();
}

/** Shared GUI process keeps leftover roster entries; prove the peer is this leader. */
async function seekLeaderPlayhead(leader: Page): Promise<string> {
  await phone.showTimeline(leader);
  const ruler = leader.getByRole("slider", { name: "Timeline position" });
  await expect(ruler).toBeVisible();
  await ruler.focus();
  await ruler.press("Home");
  await expect.poll(() => playerTimecode(leader)).toMatch(/^00:00/);
  await ruler.press("End");
  await expect
    .poll(() => playerTimecode(leader), { timeout: 8_000 })
    .not.toMatch(/^00:00\.000/);
  return playerTimecode(leader);
}

async function expectFollowerMatchesLeaderPlayhead(
  leader: Page,
  follower: Page,
): Promise<void> {
  const expected = await seekLeaderPlayhead(leader);
  await expect
    .poll(() => playerTimecode(follower), { timeout: 8_000 })
    .toBe(expected);
}

async function stopFollowing(follower: Page): Promise<void> {
  const pill = followPill(follower);
  if (!(await pill.isVisible())) {
    return;
  }
  await follower
    .getByRole("button", { name: /Stop following/ })
    .first()
    .click();
  await expect(pill).toHaveCount(0);
}

async function movePointer(
  page: Page,
  loc: ReturnType<Page["locator"]>,
  offset?: { x: number; y: number },
): Promise<{ x: number; y: number; width: number; height: number }> {
  await expect(loc).toBeVisible();
  const box = await loc.boundingBox();
  expect(box).toBeTruthy();
  const x = box!.x + (offset?.x ?? box!.width / 2);
  const y = box!.y + (offset?.y ?? box!.height / 2);
  await page.mouse.move(x, y);
  await page.mouse.move(x + 2, y);
  return box!;
}

/** The hear menu shows `mode` as the one chosen. */
async function expectAudition(page: Page, mode: Audition): Promise<void> {
  const row = page.getByRole("menuitemradio", { name: AUDITION_NAMES[mode] });
  await expect(async () => {
    await page.getByRole("button", { name: "Hear options" }).click();
    await expect(row).toHaveAttribute("aria-checked", "true", {
      timeout: 1_000,
    });
  }).toPass({ timeout: 8_000 });
  await page.keyboard.press("Escape");
  await expect(row).toBeHidden();
}

async function expectGuestListeningInMix(page: Page): Promise<void> {
  await expect(followDetail(page)).toContainText(/Listening in Mix/);
  // A guest hears the mix only: the Player has no hear menu to change it.
  await expect(page.getByRole("button", { name: "Hear options" })).toHaveCount(
    0,
  );
}

async function followPeerUntilPlayheadMirrors(
  follower: Page,
  leader: Page,
): Promise<void> {
  const candidates = await followCandidates(follower);
  for (const [i, open] of candidates.entries()) {
    if (i > 0) {
      await stopFollowing(follower);
    }
    const row = await open();
    await expect(row).toBeVisible({ timeout: 15_000 });
    const rowBox = await row.boundingBox();
    if (
      await follower.evaluate(() => matchMedia("(pointer: coarse)").matches)
    ) {
      expect(rowBox?.height ?? 0).toBeGreaterThanOrEqual(44);
    }
    await clickHTMLElement(row);
    if (!(await waitForFollowPill(follower))) {
      continue;
    }
    try {
      await expectFollowerMatchesLeaderPlayhead(leader, follower);
      return;
    } catch {
      await stopFollowing(follower);
    }
  }
  throw new Error("no live Follow peer mirrored the leader playhead");
}

async function withTwoStudioPages<T>(
  browser: Pick<Browser, "newContext">,
  viewport: { width: number; height: number },
  run: (pageA: Page, pageB: Page) => Promise<T>,
  followerViewport = viewport,
  fixedLanes = false,
): Promise<T> {
  return withShareableProject(async (projectPath) => {
    return withTwoBrowserPages(
      browser,
      { viewport },
      { viewport: followerViewport },
      async (pageA, pageB) => {
        if (fixedLanes) await pinFixedLaneHeight(pageB);
        await openHostShare(pageA, projectPath);
        await openHostShare(pageB, projectPath);
        return await run(pageA, pageB);
      },
    );
  });
}

async function withHostGuestPages<T>(
  browser: Browser,
  role: "viewer" | "editor",
  run: (host: Page, guest: Page) => Promise<T>,
  guestViewport: { width: number; height: number } = DESKTOP,
): Promise<T> {
  return withShareableProject(async (projectPath) => {
    return withTwoBrowserPages(
      browser,
      { viewport: DESKTOP },
      { viewport: guestViewport },
      async (host, guest) => {
        await openHostShare(host, projectPath);
        const token = await test.step(
          role === "editor" ? "create editor share" : "create viewer share",
          async () => createReviewShare(host, projectPath, role),
        );
        await test.step(
          role === "editor" ? "open editor guest" : "open viewer guest",
          async () => openGuestShare(guest, token),
        );
        return await run(host, guest);
      },
    );
  });
}

test("closes the first context when the second context cannot be created", async ({
  browser,
}) => {
  let firstContext: BrowserContext | undefined;
  let closed = false;
  const failingBrowser: Pick<Browser, "newContext"> = {
    newContext: async (options) => {
      if (firstContext) throw new Error("second context failed");
      firstContext = await browser.newContext(options);
      firstContext.once("close", () => {
        closed = true;
      });
      const close = firstContext.close.bind(firstContext);
      firstContext.close = async () => {
        await close();
        throw new Error("cleanup failed");
      };
      return firstContext;
    },
  };
  await expect(
    withTwoStudioPages(failingBrowser, DESKTOP, async () => {
      throw new Error("callback should not run");
    }),
  ).rejects.toThrow("second context failed");
  expect(closed).toBe(true);
});

test.describe("presence follow desktop", () => {
  test("page B follows page A then unfollows on scroll", async ({
    browser,
  }) => {
    await withTwoStudioPages(browser, DESKTOP, async (pageA, pageB) => {
      await zoomTimelineIn(pageA, { maxSteps: 16, minRangePx: 200 });
      await followPeerUntilPlayheadMirrors(pageB, pageA);
      await expect(
        pageB.locator(".timeline-area[data-following]"),
      ).toBeVisible();
      await expect(pageB.locator(".sys-presence")).toBeAttached();
      await expectPageAxeClean(pageB);

      await scrollTimelineBy(pageB, 80);
      await expect(followPill(pageB)).toHaveCount(0);
      await expect(pageB.locator(".timeline-area[data-following]")).toHaveCount(
        0,
      );
    });
  });

  test("follows the Review queue then unfollows on a stage change", async ({
    browser,
  }) => {
    await withTwoStudioPages(browser, DESKTOP, async (pageA, pageB) => {
      await followPeerUntilPlayheadMirrors(pageB, pageA);
      await openPanel(pageA, "comments");
      await expect(pageA.locator(".rv-stage")).toBeVisible();
      await expect(pageB.locator(".rv-stage")).toBeVisible();
      await expect(followPill(pageB)).toBeVisible();
      await goToStage(pageB, "edit");
      await expect(followPill(pageB)).toHaveCount(0);
    });
  });

  test("ghost on chrome then hides off-surface", async ({ browser }) => {
    await withTwoStudioPages(browser, DESKTOP, async (pageA, pageB) => {
      await expect(peopleButton(pageB)).toBeVisible({ timeout: 15_000 });
      await pageA.bringToFront();
      await movePointer(
        pageA,
        pageA.locator('[data-presence-anchor="track:guest:mute"]'),
      );
      await expect(pageB.locator(".presence-cursor--ghost")).toBeVisible({
        timeout: 8_000,
      });
      await pageA.mouse.move(DESKTOP.width - 4, DESKTOP.height - 4);
      await expect(pageB.locator(".presence-cursor--ghost")).toHaveCount(0, {
        timeout: 8_000,
      });
    });
  });

  test("a remote playhead draws a flag on the ruler and a line down into the lanes", async ({
    browser,
  }, testInfo) => {
    await withTwoStudioPages(browser, DESKTOP, async (pageA, pageB) => {
      await expect(peopleButton(pageB)).toBeVisible({ timeout: 15_000 });
      await seekLeaderPlayhead(pageA);
      const flag = pageB.locator(".sys-presence-flag").first();
      const line = pageB.locator(".sys-presence-line").first();
      await expect(flag).toBeVisible({ timeout: 8_000 });
      const ruler = await pageB.locator(".timeline-ruler").boundingBox();
      const lane = await pageB
        .locator(".lane-row[data-track-id]")
        .first()
        .boundingBox();
      const flagBox = await flag.boundingBox();
      const lineBox = await line.boundingBox();
      expect(ruler && lane && flagBox && lineBox).toBeTruthy();
      // The flag sits on the ruler, above the sticky ruler's paint.
      expect(flagBox!.y).toBeGreaterThanOrEqual(ruler!.y - 1);
      expect(flagBox!.y + flagBox!.height).toBeLessThanOrEqual(
        ruler!.y + ruler!.height + 1,
      );
      // The layer paints above the sticky ruler (it takes no pointer, so
      // elementFromPoint cannot see it; compare the stacking order).
      const zIndex = await pageB.evaluate(() => {
        const z = (sel: string) =>
          Number(getComputedStyle(document.querySelector(sel)!).zIndex);
        return {
          layer: z(".timeline-presence-window"),
          ruler: z(".timeline-ruler"),
          marker: z(".marker-lane"),
        };
      });
      expect(zIndex.layer).toBeGreaterThan(zIndex.ruler);
      expect(zIndex.layer).toBeGreaterThan(zIndex.marker);
      // The line runs from the ruler's top into the lanes.
      expect(lineBox!.y).toBeLessThanOrEqual(ruler!.y + 1);
      expect(lineBox!.y + lineBox!.height).toBeGreaterThan(lane!.y + 8);
      await expectPageAxeClean(pageB);

      const local = pageB.locator(".timeline-ruler .playhead");
      for (const page of [pageA, pageB]) {
        const position = page.getByRole("slider", {
          name: "Timeline position",
        });
        await position.press("Home");
        for (let tick = 0; tick < 3; tick += 1) {
          await position.press("ArrowRight");
        }
      }
      await expect
        .poll(() => playerTimecode(pageB))
        .toBe(await playerTimecode(pageA));
      await expect
        .poll(async () => {
          const [needle, remote] = await Promise.all([
            local.boundingBox(),
            line.boundingBox(),
          ]);
          if (!needle || !remote) return Infinity;
          return Math.abs(
            needle.x + needle.width / 2 - remote.x - remote.width / 2,
          );
        })
        .toBeLessThanOrEqual(1.5);
      await expect(flag).toBeVisible();
      const coincident = await local.boundingBox();
      expect(coincident!.x).toBeGreaterThan(ruler!.x + ruler!.width / 10);
      expect(coincident!.x).toBeLessThan(ruler!.x + ruler!.width * 0.9);
      const screenshot = testInfo.outputPath("coincident-playheads.png");
      await pageB.locator(".timeline-area").screenshot({ path: screenshot });
      await testInfo.attach("Coincident local and remote playheads", {
        path: screenshot,
        contentType: "image/png",
      });
    });
  });

  test("the remote flag stays pinned to the ruler when the lanes scroll", async ({
    browser,
  }) => {
    await withTwoStudioPages(
      browser,
      { width: 1280, height: 380 },
      async (pageA, pageB) => {
        await expect(peopleButton(pageB)).toBeVisible({ timeout: 15_000 });
        await seekLeaderPlayhead(pageA);
        const flag = pageB.locator(".sys-presence-flag").first();
        await expect(flag).toBeVisible({ timeout: 8_000 });
        const ruler = pageB.locator(".timeline-ruler");
        const lane = pageB.locator(".lane-row[data-track-id]").first();
        const scroller = pageB.locator(".timeline-scroll");
        const scroll = await scroller.evaluate((el) => ({
          start: el.scrollTop,
          room: el.scrollHeight - el.clientHeight - el.scrollTop,
        }));
        expect(scroll.room).toBeGreaterThan(20);
        const before = {
          flag: (await flag.boundingBox())!.y,
          ruler: (await ruler.boundingBox())!.y,
          lane: (await lane.boundingBox())!.y,
        };
        const by = Math.min(scroll.room, 40);
        await scroller.evaluate((el, top) => {
          el.scrollTop = top;
        }, scroll.start + by);
        await expect
          .poll(async () => (await lane.boundingBox())!.y)
          .toBeCloseTo(before.lane - by, 0);
        await expect(flag).toBeVisible();
        const rulerY = (await ruler.boundingBox())!.y;
        expect(rulerY).toBeCloseTo(before.ruler, 0);
        expect((await flag.boundingBox())!.y - rulerY).toBeCloseTo(
          before.flag - before.ruler,
          0,
        );
      },
      { width: 1280, height: 380 },
      // Fixed lane heights leave room to scroll. Fit fills the stage without scrolling.
      true,
    );
  });

  test("mirrors FX audition and mute does not unfollow", async ({
    browser,
  }) => {
    await withTwoStudioPages(browser, DESKTOP, async (pageA, pageB) => {
      await followPeerUntilPlayheadMirrors(pageB, pageA);
      await setAudition(pageA, "fx");
      await expectAudition(pageB, "fx");
      // Both tabs are the host, so M saves the mute for everyone (#386).
      const muteA = pageA.locator('[data-presence-anchor="track:guest:mute"]');
      const muteB = pageB.locator('[data-presence-anchor="track:guest:mute"]');
      // The track controls show on hover (touch-less pointer), so reach the header first.
      await trackHeaderButton(pageB, "guest").hover();
      await muteB.click();
      await expect(muteA).toHaveAttribute("data-state", "saved", {
        timeout: 8_000,
      });
      // Checked after the server has applied it, when an unfollow would show.
      await expect(followPill(pageB)).toBeVisible();
      await trackHeaderButton(pageB, "guest").hover();
      await muteB.click();
      await expect(muteA).toHaveAttribute("data-state", "off", {
        timeout: 8_000,
      });
      await expect(followPill(pageB)).toBeVisible();
    });
  });
});

test.describe("presence menu and Go to", () => {
  test("Esc closes a face's menu before it stops the follow, and Go to leaves the follow", async ({
    browser,
  }) => {
    await withTwoStudioPages(browser, DESKTOP, async (pageA, pageB) => {
      await followPeerUntilPlayheadMirrors(pageB, pageA);
      await expect(
        pageB.locator(".avatar-face[data-following]").first(),
      ).toBeVisible();
      const menu = await openPeopleMenu(pageB);
      await expect(
        menu.getByRole("menuitem", { name: "Stop following" }),
      ).toBeVisible();
      await pageB.keyboard.press("Escape");
      await expect(menu).toBeHidden();
      await expect(followPill(pageB)).toBeVisible();
      await pageB.keyboard.press("Escape");
      await expect(followPill(pageB)).toHaveCount(0);

      const again = await openPeopleMenu(pageB);
      await clickHTMLElement(
        again.getByRole("menuitem", { name: "Go to where they are" }),
      );
      await expect(again).toBeHidden();
      await expect(followPill(pageB)).toHaveCount(0);
    });
  });
});

test.describe("presence follow tablet", () => {
  test("follows from Menu People then unfollows", async ({ browser }) => {
    await withTwoStudioPages(browser, TABLET, async (pageA, pageB) => {
      await expect(pageA.locator(".stage-frame--tablet")).toBeVisible();
      await expect(pageB.locator(".stage-frame--tablet")).toBeVisible();
      await followUntilPillVisible(pageB);
      await expect(followPill(pageB)).toBeVisible();
      await expect(pageB.locator(".sys-presence")).toBeAttached();

      await clickHTMLElement(
        followPill(pageB).getByRole("button", { name: /^Stop following/ }),
      );
      await expect(followPill(pageB)).toHaveCount(0);
    });
  });
});

test.describe("presence follow phone", () => {
  test("Stop following returns to the followed peer's visible control", async ({
    browser,
  }) => {
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(
        browser,
        [WIDE_PHONE, DESKTOP, DESKTOP].map((viewport) => ({
          baseURL: e2eBaseURL,
          viewport,
        })),
        async ([follower, firstPeer, secondPeer]) => {
          if (!follower || !firstPeer || !secondPeer)
            throw new Error("The follower and both peers must be open");
          await openHostShare(follower, projectPath);
          await Promise.all([
            openHostShare(firstPeer, projectPath),
            openHostShare(secondPeer, projectPath),
          ]);
          const face = peopleButton(follower);
          const more = follower.locator(".avatar-header .avatar-more:visible");
          await expect(more).toBeVisible();
          await more.click();
          const group = follower
            .getByRole("menu", { name: "More people" })
            .getByRole("group")
            .first();
          await expect(group).toBeVisible();
          expect(await group.getAttribute("aria-label")).not.toBe(
            await face.getAttribute("aria-label"),
          );

          const stop = followPill(follower).getByRole("button", {
            name: /^Stop following/,
          });
          const stopAndExpectReturn = async (target: typeof face) => {
            await stop.focus();
            await stop.press("Enter");
            await expect(followPill(follower)).toHaveCount(0);
            await expect(target).toBeFocused();
          };
          await group
            .getByRole("menuitem", { name: "Follow", exact: true })
            .click();
          await stopAndExpectReturn(more);

          const menu = await openPeopleMenu(follower, face);
          await menu
            .getByRole("menuitem", { name: "Follow", exact: true })
            .click();
          await stopAndExpectReturn(face);
        },
      );
    });
  });

  test("the folded phone header keeps a Following pill that stops following", async ({
    browser,
  }) => {
    await withTwoStudioPages(browser, PHONE, async (_pageA, pageB) => {
      await expect(
        pageB.locator(".sys-app-header[data-right-folded]"),
      ).toBeVisible();
      await expect(pageB.locator(".avatar-header .avatar-face")).toHaveCount(0);
      await followUntilPillVisible(pageB);
      const pill = followPill(pageB);
      await expect(pill).toBeVisible();
      const stop = pill.getByRole("button", { name: /^Stop following/ });
      await expect(stop).toBeVisible();
      const vw = PHONE.width;
      const pillBox = await pill.boundingBox();
      const stopBox = await stop.boundingBox();
      expect(pillBox).toBeTruthy();
      expect(stopBox).toBeTruthy();
      expect(pillBox!.x).toBeGreaterThanOrEqual(0);
      expect(pillBox!.x + pillBox!.width).toBeLessThanOrEqual(vw);
      expect(stopBox!.x).toBeGreaterThanOrEqual(0);
      expect(stopBox!.x + stopBox!.width).toBeLessThanOrEqual(vw);
      const target = await stop.evaluate((node) => {
        const style = getComputedStyle(node, "::after");
        return {
          width: Number.parseFloat(style.width),
          height: Number.parseFloat(style.height),
        };
      });
      expect(target.width).toBeGreaterThanOrEqual(44);
      expect(target.height).toBeGreaterThanOrEqual(44);

      await stop.click();
      await expect(followPill(pageB)).toHaveCount(0);
      await expect(projectMenuButton(pageB)).toBeFocused();
    });
  });

  test("follow pill then unfollow on Listen", async ({ browser }) => {
    await withTwoStudioPages(browser, PHONE, async (pageA, pageB) => {
      await expect(pageB.locator(".stage-frame--phone")).toBeVisible();
      await followPeerUntilPlayheadMirrors(pageB, pageA);
      const pill = followPill(pageB);
      await expect(pill).toBeVisible();
      const pillBox = await pill.boundingBox();
      const vw = pageB.viewportSize()?.width ?? 390;
      expect(pillBox).toBeTruthy();
      expect(pillBox!.x).toBeGreaterThanOrEqual(0);
      expect(pillBox!.x + pillBox!.width).toBeLessThanOrEqual(vw + 1);

      await phone.showListen(pageB);
      await expect(followPill(pageB)).toHaveCount(0);
    });
  });

  test("follow survives phone to desktop remount", async ({ browser }) => {
    await withTwoStudioPages(
      browser,
      DESKTOP,
      async (_pageA, pageB) => {
        await expect(pageB.locator(".stage-frame--phone")).toBeVisible();
        await followUntilPillVisible(pageB);
        const pill = followPill(pageB);
        await expect(pill).toBeVisible();
        const label =
          (await pill.locator(".avatar-follow-text").textContent()) ?? "";
        const followed = label.match(/^Following\s+(.+)$/)?.[1]?.trim() ?? "";
        expect(followed).not.toBe("");
        await pageB.setViewportSize(DESKTOP);
        await expect(pageB.locator(".stage-frame--phone")).toHaveCount(0, {
          timeout: 8_000,
        });
        await expect(pageB.locator(".stage-frame--following")).toHaveCount(0);
        await expect(pill).toBeVisible();
        await expect(pill).toContainText(`Following ${followed}`);
      },
      PHONE,
    );
  });
});

for (const [width, root] of [
  [820, 24],
  [1_000, 32],
] as const) {
  test(`the Player Stop following target stays a fixed 44 px inside the frame at ${root}px text`, async ({
    browser,
  }) => {
    await withShareableProject(async (projectPath) => {
      await withTwoBrowserPages(
        browser,
        { viewport: DESKTOP },
        { viewport: { width, height: 900 }, hasTouch: true },
        async (leader, follower) => {
          await openHostShare(leader, projectPath);
          await goToStage(leader, "prepare");
          const token = await createReviewShare(leader, projectPath, "editor");
          await openGuestShare(follower, token);
          await followUntilPillVisible(follower);
          await follower.locator("html").evaluate((html, px) => {
            html.style.fontSize = `${px}px`;
          }, root);

          const stop = follower
            .locator(".stage-frame-player")
            .getByRole("button", { name: /^Stop following/ });
          await expect(stop).toBeVisible();
          const target = await stop.evaluate((button) => {
            const box = button.getBoundingClientRect();
            const frameRight = button
              .closest(".stage-frame")!
              .getBoundingClientRect().right;
            const cx = (box.left + box.right) / 2;
            const y = (box.top + box.bottom) / 2;
            const reaches = (x: number) =>
              button.contains(document.elementFromPoint(x, y));
            return {
              x: cx + 21,
              y,
              buttonRight: box.right,
              frameRight,
              reachesEdgeOfTarget: reaches(cx + 21) && reaches(cx - 21),
              reachesBeyond: reaches(cx + 23) || reaches(cx - 23),
              insideFrame: cx + 22 <= frameRight,
            };
          });
          expect(target.x).toBeGreaterThan(target.buttonRight);
          expect(target.reachesEdgeOfTarget).toBe(true);
          expect(target.reachesBeyond).toBe(false);
          expect(target.insideFrame).toBe(true);
          await follower.touchscreen.tap(target.x, target.y);
          await expect(stop).toHaveCount(0);
          await expect(followPill(follower)).toHaveCount(0);
        },
      );
    });
  });
}

test.describe("presence follow guest share", () => {
  test("guest follows host on a share token", async ({ browser }) => {
    await withHostGuestPages(browser, "viewer", async (pageA, pageB) => {
      await goToStage(pageA, "prepare");
      const menu = await openPeopleMenu(
        pageB,
        pageB.getByRole("button", { name: /^Host/ }),
      );
      await expect(menu).toContainText("Prepare");
      await expect(menu.getByRole("menuitem", { name: /Go to/ })).toHaveCount(
        0,
      );
      await menu.getByRole("menuitem", { name: "Follow" }).click();
      await expect(followPill(pageB)).toContainText("Following Host");
      const pill = followDetail(pageB);
      await expect(pill).toBeVisible();
      // A viewer has no timeline, so there is no presence overlay to attach.
      await expect(pill).toContainText(/in Pipeline \(host-only\)/);
      // A viewer has Review only, so the host's Prepare stage stays out of reach.
      await expect(pageB.getByRole("main", { name: "Review" })).toBeVisible();

      await setAudition(pageA, "fx");
      await expect(followDetail(pageB)).toContainText(/auditioning FX/);
      await expectGuestListeningInMix(pageB);
    });
  });

  test("the Viewer header keeps Following clear of Appearance at 700 px", async ({
    browser,
  }) => {
    await withHostGuestPages(
      browser,
      "viewer",
      async (host, guest) => {
        await goToStage(host, "prepare");
        await followUntilPillVisible(guest);
        const appearance = guest.getByRole("button", {
          name: "Appearance",
          exact: true,
        });
        const pill = followPill(guest).locator(".avatar-follow-pill");
        await expect(pill).toBeVisible();
        await expect(appearance).toBeVisible();
        const [followingBox, appearanceBox] = await Promise.all([
          pill.boundingBox(),
          appearance.boundingBox(),
        ]);
        if (!followingBox || !appearanceBox)
          throw new Error("Header controls did not render");
        expect(followingBox.x + followingBox.width).toBeLessThanOrEqual(
          appearanceBox.x + 0.5,
        );
        await appearance.click();
        await expect(
          guest.getByRole("menu", { name: "Appearance" }),
        ).toBeVisible();
        await guest.keyboard.press("Escape");
        await expect(appearance).toBeFocused();
        await pill.getByRole("button", { name: "Stop following Host" }).click();
        await expect(pill).toHaveCount(0);
      },
      { width: 700, height: 900 },
    );
  });

  test("phone guest pill keeps Stop following in the shell and carries the detail", async ({
    browser,
  }) => {
    await withHostGuestPages(
      browser,
      "viewer",
      async (host, guest) => {
        await expect(guest.locator(".stage-frame--phone")).toBeVisible();
        await goToStage(host, "prepare");
        await followUntilPillVisible(guest);
        await setAudition(host, "fx");
        const pill = followDetail(guest);
        await expect(pill).toContainText(/auditioning FX/);
        await expect(pill).toHaveAttribute("data-tip", /auditioning FX/);
        const shellBox = await guest.locator(".stage-frame").boundingBox();
        const stopBox = await pill
          .getByRole("button", { name: /^Stop following/ })
          .boundingBox();
        expect(shellBox).toBeTruthy();
        expect(stopBox).toBeTruthy();
        expect(stopBox!.x + stopBox!.width).toBeLessThanOrEqual(
          shellBox!.x + shellBox!.width + 1,
        );
      },
      NARROW_PHONE,
    );
  });

  test("editor guest Mix lock after host FX", async ({ browser }) => {
    await withHostGuestPages(browser, "editor", async (pageA, pageB) => {
      await test.step("publish host FX presence", async () => {
        await setAudition(pageA, "fx");
      });
      await test.step("follow host FX presence", async () => {
        const menu = await openPeopleMenu(pageB);
        const follows = menu.getByRole("menuitem", {
          name: "Follow",
          exact: true,
        });
        await expect(follows).toHaveCount(1, { timeout: 15_000 });
        await follows.click();
        await expect(followDetail(pageB)).toContainText(/auditioning FX/, {
          timeout: 15_000,
        });
      });
      await test.step("verify guest Mix lock", async () => {
        await expectGuestListeningInMix(pageB);
      });
    });
  });
});
