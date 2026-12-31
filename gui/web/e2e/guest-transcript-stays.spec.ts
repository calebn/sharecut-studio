import { expect, type Page, test } from "@playwright/test";
import { deferred } from "../src/test/deferred";
import { postDocumentCommand } from "./documentCommand";
import {
  cutInPlace,
  expectNoBlankFrame,
  frames,
  hostEdit,
  painted,
  REASON,
  ROLES,
  SECTION,
  SIZES,
  settled,
  startWatch,
  stopWatch,
  type Watched,
  WIDE,
  WORD,
  withGuest,
} from "./guestTranscript";
import { playButton } from "./playback";
import { parseTimecodeSec } from "./timecode";
import { selectWord } from "./transcriptEdit";

for (const role of ROLES) {
  for (const size of SIZES) {
    test(`a ${role} at ${size.width}x${size.height} keeps the transcript on screen through a host cut`, async ({
      browser,
      page,
    }) => {
      await withGuest(browser, page, { role, size }, async (guest) => {
        const words = guest.page.locator(WORD);
        const before = await words.allTextContents();
        await cutInPlace(guest, page);
        const applied = await words.allTextContents();
        await guest.page.reload();
        await expect(words).toHaveText(applied);
        await settled(guest.page);
        await guest.dropSocket();
        const seen = await frames(guest, page, "undo", 1);
        expectNoBlankFrame(
          seen.frames,
          seen.from,
          guest.log,
          "after a host Undo",
        );
        await expect(words).toHaveText(before);
      });
    });
  }
}

test("a commenter keeps the transcript on screen through a host correction", async ({
  browser,
  page,
}) => {
  await withGuest(
    browser,
    page,
    { role: "commenter", size: WIDE },
    async (guest) => {
      const seen = await frames(guest, page, "correct", 1);
      expectNoBlankFrame(
        seen.frames,
        seen.from,
        guest.log,
        "after a host correction",
      );
    },
  );
});

test("a commenter keeps the transcript on screen through two quick host cuts", async ({
  browser,
  page,
}) => {
  await withGuest(
    browser,
    page,
    { role: "commenter", size: WIDE },
    async (guest) => {
      const words = guest.page.locator(WORD);
      const before = await words.allTextContents();
      const started = await total(guest.page);
      const asked = guest.log.length;
      const watch = await startWatch(guest.page);
      await hostEdit(page, guest.projectPath, "cut", 0);
      await hostEdit(page, guest.projectPath, "cut", 1);
      // Each cut takes 5 s off the episode: the page holds both.
      await expect.poll(() => total(guest.page)).toBeCloseTo(started - 10, 1);
      await expect.poll(() => words.allTextContents()).not.toEqual(before);
      await settled(guest.page);
      expectNoBlankFrame(
        await stopWatch(guest.page),
        watch.from,
        guest.log,
        "after two quick host cuts",
      );
      expect(
        guest.log.slice(asked).filter((row) => row.includes("/document/state")),
      ).toEqual([]);
      const applied = await words.allTextContents();
      await guest.page.reload();
      await expect(words).toHaveText(applied);
      await settled(guest.page);
      await guest.dropSocket();
      const seen = await frames(guest, page, "undo", 2);
      expectNoBlankFrame(
        seen.frames,
        seen.from,
        guest.log,
        "after two quick host Undos",
      );
      await expect(words).toHaveText(before);
    },
  );
});

const clock = (page: Page) => page.locator(".sys-player-now");
const total = async (page: Page) =>
  parseTimecodeSec(
    (await page.locator(".sys-player-total").innerText())
      .replace("/", "")
      .trim(),
  );
const seconds = async (page: Page) =>
  parseTimecodeSec(await clock(page).innerText());

test("a guest keeps playing through a host cut", async ({ browser, page }) => {
  await withGuest(
    browser,
    page,
    { role: "commenter", size: WIDE },
    async ({ page: guest, projectPath }) => {
      const notice = "Playback paused because the episode changed.";
      const feedback = guest.getByRole("region", { name: "Status messages" });
      const play = playButton(guest);
      const initial = await seconds(guest);
      await play.click();
      await expect.poll(() => seconds(guest)).toBeGreaterThan(initial);

      await postDocumentCommand(
        page,
        "e2e-audio-note",
        "AddComment",
        { body: "Guest audio note", author: "Host", timeline_start: 15 },
        projectPath,
      );
      await expect(
        guest.getByRole("button", { name: /^Host 0:15 Guest audio note$/ }),
      ).toBeVisible();
      await expect(
        guest.getByRole("button", { name: "Pause", exact: true }),
      ).toBeVisible();
      await expect(feedback.getByText(notice)).toHaveCount(0);

      await hostEdit(page, projectPath, "cut", 0);
      const playing = await seconds(guest);
      await expect.poll(() => seconds(guest)).toBeGreaterThan(playing);
      await expect(
        guest.getByRole("button", { name: "Pause", exact: true }),
      ).toBeVisible();
      await expect(feedback.getByText(notice)).toHaveCount(0);
    },
  );
});

test("a slow word detail leaves the same busy Script, whose held words do not seek", async ({
  browser,
  page,
}) => {
  await withGuest(
    browser,
    page,
    { role: "commenter", size: WIDE },
    async (guest) => {
      const { page: view } = guest;
      const section = view.locator(SECTION);
      const last = view.locator(WORD).last();
      await cutInPlace(guest, page);
      // Select before the edit: a gesture on a held word is dropped, since an
      // Undo renumbers word_index.
      await selectWord(view, last);
      await expect(
        view.getByRole("toolbar", { name: "Selection actions" }),
      ).toBeVisible();
      const selectedWords = () =>
        view
          .locator(`${WORD}[data-selected]`)
          .evaluateAll((els) => els.map((el) => el.textContent?.trim()));
      const picked = await selectedWords();
      expect(picked.length).toBeGreaterThan(0);
      const before = await seconds(view);
      await guest.dropSocket();
      const { from } = await startWatch(view);
      guest.detail.delayMs = 1_500;
      await hostEdit(page, guest.projectPath, "undo", 0);

      await expect(section).toHaveAttribute("aria-busy", "true", {
        timeout: 10_000,
      });
      expect(
        await view.evaluate(
          (selector) =>
            document.querySelector(selector) ===
            (window as unknown as Watched).__scriptSection,
          SECTION,
        ),
        "the Script section is the element that was on screen before the edit",
      ).toBe(true);
      expect(await view.locator(WORD).count()).toBeGreaterThan(0);

      const anchored = await seconds(view);
      expect(
        anchored,
        "playhead anchored across the restored upstream audio",
      ).toBeGreaterThan(before);
      expect(
        anchored,
        "anchored playhead stays past the first word",
      ).toBeGreaterThan(10);

      await selectWord(view, view.locator(WORD).first());
      await painted(view);
      expect(await seconds(view), "a tap on a held word does not seek").toBe(
        anchored,
      );
      const bar = view.getByRole("toolbar", { name: "Selection actions" });
      await expect(bar).toBeVisible();
      const comment = bar.getByRole("button", { name: "Comment" });
      await expect(comment).toBeDisabled();
      await expect(comment).toHaveAttribute("data-tip", REASON);

      await expect(section).not.toHaveAttribute("aria-busy", "true", {
        timeout: 15_000,
      });
      await painted(view);
      expect(
        await selectedWords(),
        "the same words are still selected after the swap",
      ).toEqual(picked);
      await selectWord(view, view.locator(`${WORD}[data-selected]`).first());
      await painted(view);
      const heard = await seconds(view);
      await bar.getByRole("button", { name: "Comment" }).click();
      const chip = await view
        .locator(".rv-compose .sys-composer-chip .sys-mono")
        .innerText();
      // A range chip reads "start to end": the start is the words' first time.
      const pinned = parseTimecodeSec(chip.split(" to ")[0] ?? "");
      expect(
        Math.abs(pinned - heard),
        "Comment anchors to the words' new time",
      ).toBeLessThan(1.5);
      const seen = await stopWatch(view);
      expectNoBlankFrame(
        seen,
        from,
        guest.log,
        "while the word detail was slow",
      );
      const swapped = seen.filter((f) => f.t >= from && f.words > 0 && !f.same);
      expect(
        swapped.length,
        `the Script section was replaced in ${swapped.length} frame(s)\nGuest requests:\n${guest.log.join("\n")}`,
      ).toBe(0);
    },
  );
});

for (const size of SIZES) {
  const target = size.phone ? WIDE : SIZES[0];
  test(`a guest's Script selection follows its words after resizing from ${size.width} to ${target.width}px`, async ({
    browser,
    page,
  }) => {
    await withGuest(
      browser,
      page,
      { role: "commenter", size },
      async (guest) => {
        const { page: view } = guest;
        const section = view.locator(SECTION);
        const words = view.locator(`${WORD}[data-word-key^="guest:"]`);
        const selected = view.locator(`${WORD}[data-selected]`);
        const bar = view.getByRole("toolbar", { name: "Selection actions" });
        await words.last().click();
        await selectWord(view, words.last());
        await expect(selected).toHaveCount(1);
        const picked = (await selected.innerText()).trim();
        const pickedTime = await seconds(view);
        const originalKey = await selected.getAttribute("data-word-key");
        if (!originalKey) throw new Error("The selected word has no key");
        const originalSection = await section.elementHandle();
        if (!originalSection) throw new Error("Script did not mount");

        await view.setViewportSize(target);
        await settled(view);
        await expect
          .poll(() => originalSection.evaluate((el) => el.isConnected))
          .toBe(false);
        await originalSection.dispose();
        await expect(selected).toHaveText(picked);
        await selected.scrollIntoViewIfNeeded();
        await expect(
          bar.getByRole("button", { name: "Comment" }),
        ).toBeEnabled();

        await cutInPlace(guest, page);
        const survivor = words.last();
        await expect(survivor).toHaveText(picked);
        await expect(survivor).not.toHaveAttribute(
          "data-word-key",
          originalKey,
        );
        await expect(selected).toHaveText(picked);
        const survivorKey = await survivor.getAttribute("data-word-key");
        if (!survivorKey) throw new Error("The surviving word has no key");
        await expect(selected).toHaveAttribute("data-word-key", survivorKey);

        await guest.dropSocket();
        const detail = deferred<void>();
        guest.detail.waitFor = detail.promise;
        try {
          await hostEdit(page, guest.projectPath, "undo", 0);
          await expect(section).toHaveAttribute("aria-busy", "true");
          await expect(
            bar.locator('button:enabled:not([aria-disabled="true"])'),
          ).toHaveCount(0);
        } finally {
          detail.resolve();
        }
        await settled(view);
        await expect(words.last()).toHaveAttribute(
          "data-word-key",
          originalKey,
        );
        await expect(selected).toHaveText(picked);
        await expect(selected).toHaveAttribute("data-word-key", originalKey);

        await hostEdit(
          page,
          guest.projectPath,
          "cut",
          0,
          Math.max(0, pickedTime - 1),
        );
        await expect(
          view.locator(`${WORD}[data-word-key="${originalKey}"]`),
        ).toHaveCount(0);
        await settled(view);
        await expect(words.last()).not.toHaveText(picked);
        await expect(selected).toHaveCount(0);
        await expect(bar).toHaveCount(0);
      },
    );
  });
}

test("the guest Script keeps a cross-speaker selection announcement during refresh", async ({
  browser,
  page,
}) => {
  await withGuest(
    browser,
    page,
    { role: "commenter", size: WIDE },
    async (guest) => {
      const { page: view } = guest;
      const section = view.locator(SECTION);
      const status = section.getByRole("status");
      await view.locator(`${WORD}[data-word-key^="reference:"]`).last().click();
      await view
        .locator(`${WORD}[data-word-key^="guest:"]`)
        .last()
        .click({ modifiers: ["Shift"] });
      const selected = view.locator(`${WORD}[data-selected]`);
      const picked = await selected.allTextContents();
      const tracks = await selected.evaluateAll((words) => [
        ...new Set(
          words.map(
            (word) => word.getAttribute("data-word-key")?.split(":")[0],
          ),
        ),
      ]);
      expect(tracks).toEqual(["reference", "guest"]);
      await expect(status).toHaveText(/^\d+ words selected/);
      const announcement = await status.textContent();
      const spoken = await status.evaluateHandle((el) => {
        const changes: (string | null)[] = [];
        const watcher = new MutationObserver(() =>
          changes.push(el.textContent),
        );
        watcher.observe(el, {
          subtree: true,
          characterData: true,
          childList: true,
        });
        return { changes, watcher };
      });

      await cutInPlace(guest, page);
      await expect.poll(() => selected.allTextContents()).toEqual(picked);
      await painted(view);
      expect(await status.textContent()).toBe(announcement);

      await guest.dropSocket();
      const held = deferred<void>();
      guest.detail.waitFor = held.promise;
      try {
        await hostEdit(page, guest.projectPath, "undo", 0);
        await expect(section).toHaveAttribute("aria-busy", "true");
        await painted(view);
        expect(await status.textContent()).toBe(announcement);
      } finally {
        held.resolve();
      }

      await expect(section).not.toHaveAttribute("aria-busy", "true");
      await expect.poll(() => selected.allTextContents()).toEqual(picked);
      await painted(view);
      expect(
        await spoken.evaluate(({ changes, watcher }) => {
          watcher.disconnect();
          return changes;
        }),
      ).toEqual([]);
      await spoken.dispose();
      await selected.last().focus();
      await view.keyboard.press("Escape");
      await expect(selected).toHaveCount(0);
      await expect(status).toHaveText("Selection cleared");
    },
  );
});

for (const size of SIZES) {
  test(`a failed word detail can be retried with the keyboard at ${size.width}px`, async ({
    browser,
    page,
  }) => {
    await withGuest(browser, page, { role: "viewer", size }, async (guest) => {
      const { page: view } = guest;
      await cutInPlace(guest, page);
      await guest.dropSocket();
      const { from } = await startWatch(view);
      guest.detail.status = 500;
      guest.detail.delayMs = 400;
      await hostEdit(page, guest.projectPath, "undo", 0);

      const retry = view.getByRole("button", { name: "Try again" });
      await expect(retry).toBeVisible({ timeout: 15_000 });
      expect(await view.locator(WORD).count()).toBe(0);
      await expect(retry).toBeFocused();

      guest.detail.status = null;
      guest.detail.delayMs = 0;
      await view.keyboard.press("Enter");
      await expect(view.locator(WORD).first()).toBeVisible({ timeout: 15_000 });
      await expect(retry).toHaveCount(0);
      await painted(view);
      const seen = await stopWatch(view);
      expectNoBlankFrame(seen, from, guest.log, "around a failed word detail");
      await expect(view.locator(SECTION)).not.toHaveAttribute(
        "aria-busy",
        "true",
      );
    });
  });
}

test("a failed word detail leaves the focused comment field alone", async ({
  browser,
  page,
}) => {
  await withGuest(
    browser,
    page,
    { role: "commenter", size: WIDE },
    async (guest) => {
      const { page: view, projectPath, detail } = guest;
      await cutInPlace(guest, page);
      const comment = view.getByRole("textbox", {
        name: "Comment",
        exact: true,
      });
      await comment.fill("Keep this draft");
      await expect(comment).toBeFocused();

      await guest.dropSocket();
      detail.status = 500;
      detail.delayMs = 400;
      await hostEdit(page, projectPath, "undo", 0);

      await expect(
        view.getByRole("heading", { name: "The transcript didn't load" }),
      ).toBeVisible({ timeout: 15_000 });
      await expect(comment).toBeFocused();
      await expect(comment).toHaveValue("Keep this draft");
    },
  );
});
