import { expect, test } from "@playwright/test";
import { expectReadingSurfaceAxeClean } from "./axe";
import { postDocumentCommand } from "./documentCommand";
import { fontsReady } from "./fontsReady";
import { holdScripts } from "./guestBootProbes";
import {
  blankEpisodeName,
  episodeName,
  holdChunk,
  holdFirstProject,
  SIZES,
  seeEveryHint,
  withGuestLink,
} from "./guestLink";
import {
  ALL,
  HEADER_HEIGHT,
  headerBoxes,
  installProbes,
  landed,
  lateArrivals,
  NOT_WIDTH,
  near,
  type Rect,
  readProbes,
  SHIFT_BUDGET,
  type ShiftEntry,
  shiftSum,
  shot,
  status,
} from "./guestLoadingProbes";
import { createRecordRoom } from "./recordRoom";

const LANDINGS = 5;

for (const size of SIZES) {
  const height = HEADER_HEIGHT[size.name];
  test.describe(`a review link opening at ${size.width}x${size.height}`, () => {
    for (const theme of ["light", "dark"] as const) {
      test(`the header and the name hold still from the loading screen to the studio (${theme})`, async ({
        browser,
      }) => {
        await withGuestLink(browser, size, async (guest, token) => {
          const name = await episodeName(guest, token);
          await guest.emulateMedia({ colorScheme: theme });
          await installProbes(guest);
          await holdFirstProject(guest, token, 2500);
          let projectAnswered = false;
          guest.on("response", (response) => {
            if (response.url().endsWith(`/api/review/${token}/project`))
              projectAnswered = true;
          });
          const studio = await holdChunk(guest, "dawApp");
          await guest.goto(`/r/${token}`, { waitUntil: "commit" });

          let written: Awaited<ReturnType<typeof headerBoxes>>;
          await test.step("while /project is held: the name the page wrote, in the title's place", async () => {
            await expect(
              guest.locator(".sys-skeleton-block--player"),
            ).toBeVisible();
            await shot(guest, `${size.name}-${theme}-1s`);
            await expect
              .soft(status(guest))
              .toHaveText(`Loading ${name}…`, { timeout: 1000 });
            expect
              .soft(projectAnswered, "/project had not answered yet")
              .toBe(false);
            await fontsReady(guest);
            written = await headerBoxes(guest);
            expect.soft(written.host).toEqual({
              x: 0,
              y: 0,
              w: size.width,
              h: height,
            });
            expect.soft(written.block).toBeNull();
            expect.soft(written.title).not.toBeNull();
            await expect(guest.locator(".sys-header-title")).toHaveText(name);
          });

          let named: Awaited<ReturnType<typeof headerBoxes>>;
          await test.step("after /project answers, before the studio: the name in the title's place", async () => {
            await expect
              .soft(status(guest))
              .toHaveText(`Loading ${name}…`, { timeout: 6000 });
            await shot(guest, `${size.name}-${theme}-2.5s`);
            await fontsReady(guest);
            named = await headerBoxes(guest);
            expect.soft(named.host).toEqual({
              x: 0,
              y: 0,
              w: size.width,
              h: height,
            });
            await expect
              .soft(guest.locator(".sys-header-sub"))
              .toContainText("Loading…", { timeout: 3000 });
          });

          await test.step("studio mounted: same bar, same title box, before and after the version label", async () => {
            studio.release();
            await expect(guest.locator(".stage-frame--guest")).toBeVisible();
            await expect(guest.locator(".sys-header-title")).toHaveText(name);
            await fontsReady(guest);
            const first = await headerBoxes(guest);
            expect.soft(first.host).toEqual(named.host);
            near(first.title, named.title);
            near(named.title, written.title);
            await landed(guest, name);
            await shot(guest, `${size.name}-${theme}-landed`);
            const last = await headerBoxes(guest);
            expect.soft(last.host).toEqual({
              x: 0,
              y: 0,
              w: size.width,
              h: height,
            });
            near(last.title, named.title);
            const boxes = JSON.stringify({ written, named, first, last });
            test.info().annotations.push({ type: "boxes", description: boxes });
          });

          const probes = await readProbes(guest);
          await test.step("html[data-shell] is set when the studio frame is first added", () => {
            expect
              .soft(probes.shellAtFrame)
              .toBe(size.touch ? "phone" : "desktop");
          });
          await test.step("the header never says Project to a guest", () => {
            expect
              .soft(probes.titles.map((t) => t.text))
              .not.toContain("Project");
            expect(probes.titles.map((t) => t.text)).toEqual([name]);
          });
          await test.step("once the grey blocks are up they never go until the studio mounts", () => {
            const first = probes.blocks.findIndex((b) => b.count > 0);
            expect(first).toBeGreaterThanOrEqual(0);
            expect
              .soft(probes.blocks.slice(first).map((b) => b.count))
              .not.toContain(0);
          });
        });
      });

      test(`an episode with no name keeps the unnamed loading screen, in the bar the named one has (${theme})`, async ({
        browser,
      }) => {
        await withGuestLink(
          browser,
          size,
          async (guest, token, host, projectPath) => {
            blankEpisodeName(projectPath);
            expect(await episodeName(guest, token), "the name is blank").toBe(
              "",
            );
            await guest.emulateMedia({ colorScheme: theme });
            await holdFirstProject(guest, token, 1500);
            const studio = await holdChunk(guest, "dawApp");
            await guest.goto(`/r/${token}`, { waitUntil: "commit" });

            let unnamed: Awaited<ReturnType<typeof headerBoxes>>;
            await test.step("while /project is held: no name, a grey block where it goes", async () => {
              await expect(
                guest.locator(".sys-skeleton-block--player"),
              ).toBeVisible();
              await expect(status(guest)).toHaveText("Loading the episode…");
              await expect(
                guest.locator(".sys-skeleton-block--title"),
              ).toBeVisible();
              await fontsReady(guest);
              unnamed = await headerBoxes(guest);
              expect(unnamed.host).toEqual({
                x: 0,
                y: 0,
                w: size.width,
                h: height,
              });
              expect(unnamed.block).not.toBeNull();
              expect(unnamed.title).toBeNull();
              await expect(guest.locator(".sys-header-title")).toHaveCount(0);
              const text = await guest
                .locator("main.guest-loading")
                .innerText();
              expect(text.toLowerCase()).not.toContain("project");
              await expectReadingSurfaceAxeClean(guest);
            });
            studio.release();
            await expect(guest.locator(".stage-frame--guest")).toBeVisible();

            await test.step("named: the same bar, the same box", async () => {
              const name = "Pilot episode";
              await postDocumentCommand(
                host,
                "name-writer",
                "RenameProject",
                { name },
                projectPath,
              );
              await holdFirstProject(guest, token, 1500);
              const second = await holdChunk(guest, "dawApp");
              await guest.goto(`/r/${token}`, { waitUntil: "commit" });
              await expect(status(guest)).toHaveText(`Loading ${name}…`);
              await fontsReady(guest);
              const named = await headerBoxes(guest);
              expect(named.host).toEqual(unnamed.host);
              second.release();
            });
          },
        );
      });

      test(`the landing moves nothing (${theme}): layout shift under ${SHIFT_BUDGET} in each of ${LANDINGS} landings`, async ({
        browser,
      }) => {
        await withGuestLink(browser, size, async (guest, token) => {
          const name = await episodeName(guest, token);
          await guest.emulateMedia({ colorScheme: theme });
          await installProbes(guest);
          const runs: { sum: number; entries: ShiftEntry[] }[] = [];
          for (let run = 0; run < LANDINGS; run += 1) {
            await holdFirstProject(guest, token, 1500);
            await guest.goto(`/r/${token}`, { waitUntil: "commit" });
            await landed(guest, name);
            await lateArrivals(guest, size.touch);
            const probes = await readProbes(guest);
            runs.push({ sum: shiftSum(probes), entries: probes.shifts });
          }
          test.info().annotations.push({
            type: "layout-shift",
            description: JSON.stringify(runs),
          });
          for (const run of runs) {
            expect(run.sum, JSON.stringify(run.entries)).toBeLessThan(
              SHIFT_BUDGET,
            );
            // The role button, the Listen strip and the header's right side
            // have their final size at the studio frame's first paint on a
            // phone; none of them is a source of any shift.
            const moved = run.entries.flatMap((entry) =>
              entry.sources.map((source) => source.node),
            );
            expect(moved).not.toContain("span.sys-role");
            if (size.touch) {
              expect(moved).not.toContain("div.sys-overview");
              expect(moved).not.toContain("div.sys-header-right");
            }
          }
        });
      });
    }

    test("a slow guest document and bundle count toward the wait for Retry", async ({
      browser,
    }) => {
      await withGuestLink(browser, size, async (guest, token) => {
        const name = await episodeName(guest, token);
        await installProbes(guest);
        await guest.route(`**/r/${token}`, async (route) => {
          await new Promise((resolve) => setTimeout(resolve, 275));
          await route.fallback();
        });
        const scripts = await holdScripts(guest, 2100);
        const studio = await holdChunk(guest, "dawApp");
        await guest.goto(`/r/${token}`, { waitUntil: "commit" });

        try {
          await expect(guest.locator(".sys-header-title")).toHaveText(name);
          expect(scripts.released()).toBe(false);
          const retry = guest.getByRole("button", { name: "Retry" });
          await expect(retry).toBeVisible({ timeout: 8000 });
          const { firstLoadingAt, stillLoadingAt } = await readProbes(guest);
          expect(firstLoadingAt).toBeGreaterThanOrEqual(250);
          test.info().annotations.push({
            type: "retry-after-navigation-ms",
            description: String(stillLoadingAt),
          });
          expect(stillLoadingAt).toBeGreaterThan(3900);
          expect(stillLoadingAt).toBeLessThan(5000);
        } finally {
          studio.release();
        }
      });
    });

    test("Still loading… stays 4 s from navigation across the studio handoff", async ({
      browser,
    }) => {
      await withGuestLink(browser, size, async (guest, token) => {
        await installProbes(guest);
        await holdFirstProject(guest, token, 1000);
        const studio = await holdChunk(guest, "dawApp");
        await guest.goto(`/r/${token}`, { waitUntil: "commit" });
        try {
          await expect(guest.getByText("Still loading…")).toBeVisible({
            timeout: 8000,
          });
          const { stillLoadingAt } = await readProbes(guest);
          expect(stillLoadingAt).toBeGreaterThan(3900);
          expect(stillLoadingAt).toBeLessThan(4600);
        } finally {
          studio.release();
        }
      });
    });

    test("the loading screen says what it is in the guest's words, and never project", async ({
      browser,
    }) => {
      await withGuestLink(browser, size, async (guest, token) => {
        const name = await episodeName(guest, token);
        await holdFirstProject(guest, token, 2000);
        const studio = await holdChunk(guest, "dawApp");
        await guest.goto(`/r/${token}`, { waitUntil: "commit" });
        await expect(status(guest)).toHaveText(`Loading ${name}…`, {
          timeout: 1000,
        });
        const namedText = await guest.locator("main.guest-loading").innerText();
        expect(namedText.toLowerCase()).not.toContain("project");
        expect(namedText).toContain(name);
        studio.release();
      });
    });

    test("axe finds nothing on the loading screen, with the name the page gave", async ({
      browser,
    }) => {
      await withGuestLink(browser, size, async (guest, token) => {
        const name = await episodeName(guest, token);
        await holdFirstProject(guest, token, 1500);
        const studio = await holdChunk(guest, "dawApp");
        await guest.goto(`/r/${token}`, { waitUntil: "commit" });
        await expect(
          guest.locator(".sys-skeleton-block--player"),
        ).toBeVisible();
        await expect(status(guest)).toHaveText(`Loading ${name}…`, {
          timeout: 1000,
        });
        await expectReadingSurfaceAxeClean(guest);
        studio.release();
      });
    });

    test("the title's box is the same in every state of the sub line under it", async ({
      browser,
    }) => {
      await withGuestLink(browser, size, async (guest, token) => {
        const name = await episodeName(guest, token);
        const open = async () => {
          await holdFirstProject(guest, token, 800);
          const studio = await holdChunk(guest, "dawApp");
          await guest.goto(`/r/${token}`, { waitUntil: "commit" });
          await expect(status(guest)).toHaveText(`Loading ${name}…`, {
            timeout: 8000,
          });
          await fontsReady(guest);
          const loading = await headerBoxes(guest);
          studio.release();
          await landed(guest, name);
          return { loading, landed: await headerBoxes(guest) };
        };
        const states: Record<string, Rect | null> = {};
        const first = await open();
        states["loading, first visit"] = first.loading.title;
        states["landed, with the hint"] = first.landed.title;
        const hint = guest.getByRole("note");
        await expect(hint).toBeVisible();
        await hint.getByRole("button", { name: "Dismiss hint" }).click();
        await expect(hint).toBeHidden();
        const dismissed = await headerBoxes(guest);
        states["landed, hint dismissed"] = dismissed.title;
        await seeEveryHint(guest);
        const returning = await open();
        await expect(guest.getByRole("note")).toHaveCount(0);
        states["loading, returning"] = returning.loading.title;
        states["landed, returning"] = returning.landed.title;
        test.info().annotations.push({
          type: "title-boxes",
          description: JSON.stringify(states),
        });
        for (const [state, box] of Object.entries(states))
          near(box, first.loading.title, 1, ALL, state);
      });
    });

    test("an Editor link keeps the title and save mark centred in the header", async ({
      browser,
    }) => {
      await withGuestLink(
        browser,
        size,
        async (guest, token) => {
          const name = await episodeName(guest, token);
          await seeEveryHint(guest);
          await guest.goto(`/r/${token}`);
          await landed(guest, name);
          const historySlot = size.touch
            ? ".sys-player-history"
            : ".sys-header-history";
          await expect(
            guest.locator(historySlot).getByRole("button", { name: "Undo" }),
          ).toBeVisible();
          await expect(
            guest.locator(historySlot).getByRole("button", { name: "Redo" }),
          ).toBeVisible();
          const boxes = await guest.evaluate(() => {
            const box = (el: Element | null | undefined) => {
              const r = el?.getBoundingClientRect();
              return r ? { y: r.y, h: r.height } : null;
            };
            const bar = document.querySelector(".sys-app-header");
            const cell = document.querySelector(".sys-header-left");
            const buttons = cell?.querySelectorAll(
              ".sys-header-history button",
            );
            return {
              bar: box(bar),
              cell: box(cell),
              column: box(cell?.querySelector(".sys-header-guest")),
              title: box(cell?.querySelector(".sys-header-title")),
              undo: box(buttons?.[0]),
              redo: box(buttons?.[1]),
              save: box(cell?.querySelector(".sys-save")),
            };
          });
          const middle = (b: { y: number; h: number } | null) =>
            (b?.y ?? 0) + (b?.h ?? 0) / 2;
          // 42 px: the name's 18 px line and the 24 px line under it.
          expect(boxes.column?.h).toBeCloseTo(42, 0);
          expect(boxes.title?.h).toBeCloseTo(18, 0);
          for (const control of [
            boxes.column,
            boxes.save,
            ...(size.touch ? [] : [boxes.undo, boxes.redo]),
          ]) {
            expect(control).not.toBeNull();
            expect(
              Math.abs(middle(control) - middle(boxes.bar)),
            ).toBeLessThanOrEqual(0.5);
          }
        },
        "editor",
      );
    });

    const NAMES = {
      "120 unbroken characters": "x".repeat(120),
      Arabic: "الحلقة الأولى من البودكاست",
      Hebrew: "הפרק הראשון של ההסכת",
      "markup characters": `A <B> & "C" '`,
    };
    for (const [kind, odd] of Object.entries(NAMES)) {
      test(`a name of ${kind} keeps its box from the loading screen to the studio`, async ({
        browser,
      }) => {
        await withGuestLink(
          browser,
          size,
          async (guest, token, host, projectPath) => {
            await postDocumentCommand(
              host,
              "name-writer",
              "RenameProject",
              {
                name: odd,
              },
              projectPath,
            );
            await holdFirstProject(guest, token, 1500);
            const studio = await holdChunk(guest, "dawApp");
            await guest.goto(`/r/${token}`, { waitUntil: "commit" });
            await expect(status(guest)).toHaveText(`Loading ${odd}…`, {
              timeout: 8000,
            });
            await fontsReady(guest);
            const before = await headerBoxes(guest);
            studio.release();
            await expect(guest.locator(".stage-frame--guest")).toBeVisible();
            await expect(guest.locator(".sys-header-title")).toHaveText(odd);
            await fontsReady(guest);
            const after = await headerBoxes(guest);
            expect(after.host).toEqual(before.host);
            // A long name ends in an ellipsis at the room the right-hand
            // controls leave, which the loading header does not have yet.
            const compare =
              kind === "120 unbroken characters" ? NOT_WIDTH : ALL;
            near(after.title, before.title, 1, compare);
            await expect(guest.locator(".sys-header-sub")).not.toContainText(
              "Shared link",
            );
            near((await headerBoxes(guest)).title, before.title, 1, compare);
          },
        );
      });
    }

    test("a link the server does not know shows the loading frame with no name, and never the episode's name", async ({
      browser,
    }) => {
      await withGuestLink(browser, size, async (guest, token) => {
        const name = await episodeName(guest, token);
        const unknown = `${token.slice(0, -4)}${token.endsWith("aaaa") ? "bbbb" : "aaaa"}`;
        await installProbes(guest);
        await holdFirstProject(guest, unknown, 1500);
        await guest.goto(`/r/${unknown}`, { waitUntil: "commit" });
        await expect(status(guest)).toHaveText("Loading the episode…");
        await expect(guest.locator(".sys-skeleton-block--title")).toBeVisible();
        await expect(guest.locator(".sys-header-title")).toHaveCount(0);
        await expect(
          guest.getByRole("main").getByRole("heading"),
        ).toBeVisible();
        expect(await guest.content()).not.toContain(name);
        const probes = await readProbes(guest);
        expect(probes.titles.map((t) => t.text)).not.toContain(name);
      });
    });

    test("the host's own header still begins on Project", async ({
      browser,
    }) => {
      await withGuestLink(browser, size, async (_guest, _token, host) => {
        await installProbes(host);
        await host.reload();
        // The loading screen is a .stage-frame too: wait for the header itself.
        await expect(host.locator(".sys-header-title")).toBeAttached();
        const probes = await readProbes(host);
        expect(probes.titles[0]?.text).toBe("Project");
      });
    });
  });
}

test("the recording room's loading screen keeps its words and its grey header block", async ({
  browser,
}) => {
  await withGuestLink(
    browser,
    SIZES[0],
    async (guest, _token, host, projectPath) => {
      const room = await createRecordRoom(host, projectPath);
      const chunk = await holdChunk(guest, "GuestRoomApp");
      await guest.goto(`/rec/${room.guest.token}`, { waitUntil: "commit" });
      await expect(guest.getByRole("status")).toHaveText("Joining the room…");
      await expect(guest.locator(".sys-skeleton-block--header")).toBeVisible();
      await expect(guest.locator(".sys-app-header-host")).toHaveCount(0);
      chunk.release();
    },
  );
});
