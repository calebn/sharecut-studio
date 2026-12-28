import { expect, type Locator, type Page, test } from "@playwright/test";
import { expectPageAxeClean } from "../e2e/axe";
import { openHostProject } from "../e2e/overlayReachability";
import { setRootFontSize } from "../e2e/rootFontSize";
import { withShareableProject } from "../e2e/shareableProject";
import {
  goToStage,
  openDeliverOutput,
  openProject,
  openProjectMenuItem,
  selectRangeSec,
} from "../e2e/stageNav";
import { ownsStudioAxe } from "../e2e/studioAxeOwnership";
import { inspectTrack } from "../e2e/trackHeader";

const SUBPIXEL_TOLERANCE = 1;

async function expectSegmentedContained(
  page: Page,
  group: Locator,
  container: Locator,
): Promise<void> {
  await expect(group).toBeVisible();
  const doc = await page.evaluate(() => ({
    sw: document.documentElement.scrollWidth,
    cw: document.documentElement.clientWidth,
  }));
  expect(doc.sw).toBeLessThanOrEqual(doc.cw + SUBPIXEL_TOLERANCE);

  const [groupMetrics, containerRect] = await Promise.all([
    group.evaluate((el) => {
      const gr = el.getBoundingClientRect();
      const buttons = [...el.querySelectorAll("button")].map((btn) => {
        const br = btn.getBoundingClientRect();
        return {
          text: btn.textContent?.trim() ?? "",
          left: br.left,
          right: br.right,
          top: br.top,
          bottom: br.bottom,
          sw: btn.scrollWidth,
          cw: btn.clientWidth,
          sh: btn.scrollHeight,
          ch: btn.clientHeight,
        };
      });
      return {
        left: gr.left,
        right: gr.right,
        sw: el.scrollWidth,
        cw: el.clientWidth,
        buttons,
      };
    }),
    container.evaluate((el) => {
      const r = el.getBoundingClientRect();
      return {
        left: r.left,
        right: r.right,
        sw: el.scrollWidth,
        cw: el.clientWidth,
      };
    }),
  ]);

  expect(groupMetrics.sw).toBeLessThanOrEqual(
    groupMetrics.cw + SUBPIXEL_TOLERANCE,
  );
  expect(groupMetrics.left).toBeGreaterThanOrEqual(
    containerRect.left - SUBPIXEL_TOLERANCE,
  );
  expect(groupMetrics.right).toBeLessThanOrEqual(
    containerRect.right + SUBPIXEL_TOLERANCE,
  );
  expect(groupMetrics.buttons.length).toBeGreaterThanOrEqual(2);

  for (const btn of groupMetrics.buttons) {
    expect(btn.sw, `segment "${btn.text}" horizontal clip`).toBeLessThanOrEqual(
      btn.cw + SUBPIXEL_TOLERANCE,
    );
    expect(btn.sh, `segment "${btn.text}" vertical clip`).toBeLessThanOrEqual(
      btn.ch + SUBPIXEL_TOLERANCE,
    );
    expect(btn.left).toBeGreaterThanOrEqual(
      groupMetrics.left - SUBPIXEL_TOLERANCE,
    );
    expect(btn.right).toBeLessThanOrEqual(
      groupMetrics.right + SUBPIXEL_TOLERANCE,
    );
  }

  for (let i = 0; i < groupMetrics.buttons.length; i += 1) {
    const a = groupMetrics.buttons[i]!;
    for (let j = i + 1; j < groupMetrics.buttons.length; j += 1) {
      const b = groupMetrics.buttons[j]!;
      const ix = Math.min(a.right, b.right) - Math.max(a.left, b.left);
      const iy = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
      expect(
        ix > 2 && iy > 2,
        `segments "${a.text}" and "${b.text}" overlap`,
      ).toBe(false);
    }
  }
}

async function buttonPalette(locator: Locator) {
  return locator.evaluate((el) => {
    const s = getComputedStyle(el);
    const probe = el.ownerDocument.createElement("div");
    probe.style.cssText =
      "position:fixed;inset:0 auto auto 0;visibility:hidden;forced-color-adjust:none;background:Highlight;color:HighlightText;border:1px solid ButtonText;";
    el.ownerDocument.body.appendChild(probe);
    const p = getComputedStyle(probe);
    const system = {
      highlight: p.backgroundColor,
      highlightText: p.color,
      buttonText: p.borderTopColor,
    };
    probe.remove();
    return {
      bg: s.backgroundColor,
      fg: s.color,
      borderTop: s.borderTopColor,
      borderWidth: Number.parseFloat(s.borderTopWidth),
      system,
    };
  });
}

async function expectForcedGatedChoice(
  gated: Locator,
  unchosen: Locator,
): Promise<void> {
  const look = (locator: Locator) =>
    locator.evaluate((el) => {
      const probe = el.ownerDocument.body.appendChild(
        el.ownerDocument.createElement("div"),
      );
      probe.style.cssText =
        "forced-color-adjust:none;color:GrayText;background:ButtonFace";
      const system = getComputedStyle(probe);
      const style = getComputedStyle(el);
      const result = {
        ink: [style.color, style.borderTopColor],
        face: style.backgroundColor,
        grayText: system.color,
        buttonFace: system.backgroundColor,
      };
      probe.remove();
      return result;
    });
  const expectLook = () =>
    expect(async () => {
      const chosen = await look(gated);
      expect(chosen.ink).toEqual([chosen.grayText, chosen.grayText]);
      expect(chosen.face).toBe(chosen.buttonFace);
    }).toPass();
  await expectLook();
  await expectPressedShows(gated);
  await gated.hover();
  await expectLook();
  await gated.page().mouse.move(0, 0);
  expect((await look(unchosen)).ink).not.toEqual((await look(gated)).ink);
}

/** The pressed state changes what is painted, whatever the button holds. */
async function expectPressedShows(button: Locator): Promise<void> {
  const pressed = await button.screenshot({ animations: "disabled" });
  // ToggleButton draws the state from `.active` too.
  const setPressed = (on: boolean) =>
    button.evaluate((el, next) => {
      el.setAttribute("aria-pressed", String(next));
      el.classList.toggle("active", next);
    }, on);
  await setPressed(false);
  const released = await button.screenshot({ animations: "disabled" });
  await setPressed(true);
  // A count of clearly changed pixels: antialiasing alone is not a mark.
  const changed = await button.page().evaluate(
    async ([a, b]) => {
      const pixels = async (png: string) => {
        const bytes = Uint8Array.from(atob(png), (c) => c.charCodeAt(0));
        const image = await createImageBitmap(new Blob([bytes]));
        const context = new OffscreenCanvas(
          image.width,
          image.height,
        ).getContext("2d")!;
        context.drawImage(image, 0, 0);
        return context.getImageData(0, 0, image.width, image.height).data;
      };
      const [one, two] = await Promise.all([pixels(a!), pixels(b!)]);
      let count = 0;
      for (let i = 0; i < one.length; i += 4) {
        const delta = [0, 1, 2].reduce(
          (sum, c) => sum + Math.abs(one[i + c]! - two[i + c]!),
          0,
        );
        if (delta > 60) count += 1;
      }
      return count;
    },
    [pressed.toString("base64"), released.toString("base64")],
  );
  expect(changed, "pixels the pressed state changes").toBeGreaterThan(40);
}

async function expectForcedActiveMatchesSystem(
  page: Page,
  active: Locator,
  inactive: Locator,
): Promise<void> {
  await active.hover();
  await expect(async () => {
    const hovered = await buttonPalette(active);
    expect(hovered.borderWidth).toBeGreaterThan(0);
    expect(hovered.bg).toBe(hovered.system.highlight);
    expect(hovered.fg).toBe(hovered.system.highlightText);
    expect(hovered.borderTop).toBe(hovered.system.buttonText);
  }).toPass();

  await page.mouse.move(0, 0);
  await expect(async () => {
    const [rest, off] = await Promise.all([
      buttonPalette(active),
      buttonPalette(inactive),
    ]);
    expect(rest.borderWidth).toBeGreaterThan(0);
    expect(rest.bg).toBe(rest.system.highlight);
    expect(rest.fg).toBe(rest.system.highlightText);
    expect(rest.borderTop).toBe(rest.system.buttonText);
    expect(rest.bg).not.toBe(off.bg);
    expect(rest.fg).not.toBe(off.fg);
  }).toPass();
}

test.describe("segmented controls and forced-colors active state compat (Chromium & WebKit)", () => {
  test("wraps ExportRangeOptions inside split popover at 1024x768 desktop without horizontal overflow on Chromium and WebKit", async ({
    page,
    browserName,
  }) => {
    await page.setViewportSize({ width: 1024, height: 768 });
    await withShareableProject(async (projectPath) => {
      await openProject(page, projectPath);
      await selectRangeSec(page, "1", "3");
      const bar = page.getByRole("toolbar", {
        name: /^(Selection|Edit) actions$/,
      });
      await bar
        .getByRole("button", { name: "Export options", exact: true })
        .click();

      const popover = page.getByRole("dialog", { name: "Export options" });
      await expect(popover).toBeVisible();
      const sourceGroup = popover.getByRole("group", { name: "Source" });
      await expectSegmentedContained(page, sourceGroup, popover);

      await popover.getByRole("button", { name: "Selected tracks" }).click();
      await expect(
        popover.getByRole("button", { name: "Selected tracks" }),
      ).toHaveAttribute("aria-pressed", "true");

      if (ownsStudioAxe({ suite: "compat", engine: browserName })) {
        await expectPageAxeClean(page);
      }
    });
  });

  test("wraps Settings Appearance and grows Deliver Range segments cleanly at 200% text across 1024x768 and 320x568 on Chromium and WebKit", async ({
    page,
    browserName,
  }) => {
    await page.setViewportSize({ width: 320, height: 568 });
    await openHostProject(page);
    await setRootFontSize(page, 32);

    await openProjectMenuItem(page, "Settings…");
    const settings = page.getByRole("dialog", { name: "Settings" });
    await expect(settings).toBeVisible();
    const appearance = settings.getByRole("radiogroup", {
      name: "Appearance",
    });
    await expectSegmentedContained(page, appearance, settings);
    await settings.getByRole("button", { name: "Close", exact: true }).click();

    await page.setViewportSize({ width: 1024, height: 768 });
    await setRootFontSize(page, 32);
    await goToStage(page, "deliver");
    await openDeliverOutput(page, "Episode file");
    const episodeRegion = page.getByRole("region", { name: "Episode file" });
    const rangeGroup = episodeRegion.getByRole("group", { name: "Range" });
    await expectSegmentedContained(page, rangeGroup, episodeRegion);
    await rangeGroup.getByRole("button", { name: "Part…" }).click();
    await expect(
      rangeGroup.getByRole("button", { name: "Part…" }),
    ).toHaveAttribute("aria-pressed", "true");
    await expectSegmentedContained(page, rangeGroup, episodeRegion);

    if (ownsStudioAxe({ suite: "compat", engine: browserName })) {
      await expectPageAxeClean(page);
    }
  });

  test.describe("forced colors active", () => {
    test.use({ forcedColors: "active" });

    test("marks a gated, pressed icon-only choice while a save is held", async ({
      page,
    }) => {
      await page.setViewportSize({ width: 1280, height: 800 });
      await withShareableProject(async (projectPath) => {
        await openProject(page, projectPath);
        await inspectTrack(page, "reference");
        const kinds = page.getByRole("group", { name: "Kind", exact: true });
        const next = kinds.locator('button[aria-pressed="false"]').first();
        const name = (await next.getAttribute("aria-label")) ?? "";
        let release = () => {};
        const held = new Promise<void>((resolve) => {
          release = resolve;
        });
        await page.route("**/api/document/command**", async (route) => {
          if (route.request().postDataJSON()?.type === "SetTrackMeta") {
            await held;
          }
          await route.continue();
        });
        try {
          const gated = kinds.getByRole("button", { name, exact: true });
          await gated.click();
          // The pick shows at once and every kind waits for the save.
          await expect(gated).toHaveAttribute("aria-pressed", "true");
          await expect(gated).toHaveAttribute("aria-disabled", "true");
          await page.mouse.move(0, 0);
          await expectPressedShows(gated);
        } finally {
          release();
        }
      });
    });

    test("distinguishes active segmented and standalone ToggleButton controls in forced-colors mode on Chromium and WebKit", async ({
      page,
      browserName,
    }) => {
      await page.setViewportSize({ width: 1024, height: 768 });
      await withShareableProject(async (projectPath) => {
        await openProject(page, projectPath);
        await openProjectMenuItem(page, "Settings…");
        const settings = page.getByRole("dialog", { name: "Settings" });
        const appearance = settings.getByRole("radiogroup", {
          name: "Appearance",
        });
        const darkRadio = appearance.getByRole("radio", { name: "Dark" });
        const lightRadio = appearance.getByRole("radio", { name: "Light" });
        await lightRadio.click();
        await expect(lightRadio).toHaveAttribute("aria-checked", "true");
        await expectForcedActiveMatchesSystem(page, lightRadio, darkRadio);
        await settings
          .getByRole("button", { name: "Close", exact: true })
          .click();

        await selectRangeSec(page, "1", "3");
        const bar = page.getByRole("toolbar", {
          name: /^(Selection|Edit) actions$/,
        });
        await bar
          .getByRole("button", { name: "Export options", exact: true })
          .click();
        const popover = page.getByRole("dialog", { name: "Export options" });
        const wavBtn = popover.getByRole("button", { name: /WAV/ });
        const mp3Btn = popover.getByRole("button", { name: /MP3/ });
        await expect(wavBtn).toHaveAttribute("aria-pressed", "true");
        await expect(mp3Btn).toHaveAttribute("aria-pressed", "false");
        await expect(wavBtn).toHaveAttribute("aria-disabled", "true");
        await expectForcedGatedChoice(wavBtn, mp3Btn);
        await mp3Btn.click();
        await expect(mp3Btn).toHaveAttribute("aria-pressed", "true");
        await expect(wavBtn).not.toHaveAttribute("aria-disabled", "true");
        const m4aBtn = popover.getByRole("button", { name: /M4A/ });
        await expect(m4aBtn).toHaveAttribute("aria-pressed", "false");
        await expectForcedActiveMatchesSystem(page, wavBtn, m4aBtn);

        const abTrack = page.locator(".sys-player .sys-player-ab.ui-segmented");
        const abStyles = await abTrack.evaluate((el) => {
          const s = getComputedStyle(el);
          const btn = el.querySelector("button");
          const bs = btn ? getComputedStyle(btn) : null;
          return {
            flexWrap: s.flexWrap,
            whiteSpace: bs?.whiteSpace ?? "",
          };
        });
        expect(abStyles.flexWrap).toBe("nowrap");
        expect(abStyles.whiteSpace).toBe("nowrap");

        if (ownsStudioAxe({ suite: "compat", engine: browserName })) {
          await expectPageAxeClean(page);
        }
      });
    });
  });
});
