import { expect, type Locator, test } from "@playwright/test";
import { timelineTestIds } from "../src/timeline/selectors";
import { expectPageAxeClean } from "./axe";
import { contrastRatio } from "./contrastRatio";
import { e2eProjectPath } from "./env";
import { settleAnimations } from "./motion";
import { openPhoneTimeline } from "./phoneTimeline";
import { playButton } from "./playback";
import {
  expandPlayer,
  openProject,
  openProjectDialog,
  openProjectMenu,
} from "./stageNav";
import { setTheme, withAppearance } from "./theme";
import { waitForWaveformsSettled } from "./waveformHook";

test("stage follows the theme and motion respects preference", async ({
  page,
}) => {
  await page.emulateMedia({ colorScheme: "light", reducedMotion: "reduce" });
  await openProject(page, e2eProjectPath);
  await expect(page.getByTestId(timelineTestIds.lane).first()).toBeVisible();

  for (const theme of ["light", "dark"] as const) {
    await setTheme(page, theme);
    const colors = await page.evaluate(() => {
      const timeline = document.querySelector(".timeline-area");
      if (!timeline) {
        throw new Error("Timeline did not mount");
      }
      const control = document.createElement("button");
      control.className = "ui-control";
      document.body.appendChild(control);
      const controlMotion = getComputedStyle(control).transitionDuration;
      control.remove();
      const ruler = document.createElement("div");
      ruler.className = "timeline-ruler";
      const rulerPlayhead = document.createElement("div");
      rulerPlayhead.className = "playhead";
      ruler.appendChild(rulerPlayhead);
      document.body.appendChild(ruler);
      const glowStyle = getComputedStyle(rulerPlayhead, "::before");
      const rulerGlow = glowStyle.backgroundImage;
      // The ruler glow is the stage element that transitions; reduced
      // motion must zero it.
      const rulerMotion = glowStyle.transitionDuration;
      ruler.remove();
      return {
        timeline: getComputedStyle(timeline).backgroundColor,
        rulerMotion,
        controlMotion,
        rulerGlow,
      };
    });
    // Light mode gets a light stage; dark mode keeps the stage darkest.
    expect(colors.timeline).toBe(
      theme === "light" ? "rgb(238, 241, 240)" : "rgb(14, 12, 11)",
    );
    expect(colors.rulerMotion).toBe("0s");
    expect(colors.controlMotion).toBe("0s");
    expect(colors.rulerGlow).toContain("gradient");
    await expectPageAxeClean(page);
  }

  await page.emulateMedia({ reducedMotion: "no-preference" });
  await expect
    .poll(() =>
      page.evaluate(() => {
        const control = document.createElement("button");
        control.className = "ui-control";
        const ruler = document.createElement("div");
        ruler.className = "timeline-ruler";
        const rulerPlayhead = document.createElement("div");
        rulerPlayhead.className = "playhead";
        ruler.appendChild(rulerPlayhead);
        document.body.append(control, ruler);
        const motion = [
          getComputedStyle(control).transitionDuration,
          getComputedStyle(rulerPlayhead, "::before").transitionDuration,
        ];
        control.remove();
        ruler.remove();
        return motion.includes("0s") ? "0s" : "moving";
      }),
    )
    .toBe("moving");
});

test("fixed phone playhead uses the stage playhead in each theme", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await openProject(page, e2eProjectPath);
  await openPhoneTimeline(page);
  const playhead = page.locator(
    ".timeline-area--fixed-playhead .playhead--fixed",
  );
  await expect(playhead).toBeVisible();
  for (const [theme, color] of [
    ["light", "rgb(223, 75, 40)"],
    ["dark", "rgb(255, 109, 72)"],
  ] as const) {
    await setTheme(page, theme);
    expect(
      await playhead.evaluate(
        (element) => getComputedStyle(element).backgroundColor,
      ),
      theme,
    ).toBe(color);
  }
});

for (const viewport of [
  { width: 1440, height: 900 },
  { width: 1280, height: 720 },
  { width: 768, height: 1024 },
  { width: 390, height: 844 },
]) {
  test(`header plane ends at the track headers at ${viewport.width}px`, async ({
    page,
  }) => {
    await page.setViewportSize(viewport);
    await openProject(page, e2eProjectPath);
    if (viewport.width < 768) {
      await openPhoneTimeline(page);
    }
    // The loading skeleton draws busy header rows; wait for the loaded ones.
    await expect(
      page.locator('.timeline-scroll .track-headers:not([aria-busy="true"])'),
    ).toBeVisible();
    const plane = await page.evaluate(() => {
      const headers = document.querySelector(".timeline-scroll .track-headers");
      const scroll = document.querySelector(".timeline-scroll");
      if (!headers || !scroll) {
        throw new Error("timeline did not mount");
      }
      return {
        headers: Math.round(headers.getBoundingClientRect().width),
        gradient: getComputedStyle(scroll).backgroundImage,
      };
    });
    // The paper header plane must stop where the header column stops, or a
    // strip of it leaks into the stage (#20 review).
    expect(plane.gradient).toContain(`${plane.headers}px`);
  });
}

test("light Player keeps a stable play hover paint and a track header shows its controls on hover", async ({
  page,
}) => {
  await page.emulateMedia({ colorScheme: "light", reducedMotion: "reduce" });
  await openProject(page, e2eProjectPath);
  await expect(page.getByTestId(timelineTestIds.lane).first()).toBeVisible();
  await setTheme(page, "light");

  const play = playButton(page);
  const playPaint = (element: typeof play) =>
    element.evaluate((node) => {
      const style = getComputedStyle(node);
      return {
        fill: style.backgroundColor,
        image: style.backgroundImage,
        shadow: style.boxShadow,
        color: style.color,
      };
    });
  const playRest = await playPaint(play);
  await play.hover();
  expect(await playPaint(play)).toEqual(playRest);

  // Nothing is set on the first track, so its Mute, Solo and level wait for the pointer.
  const row = page.locator(".sys-track").first();
  const controls = row.locator(".sys-track-controls");
  await expect(controls).toHaveCSS("opacity", "0");
  await row.hover();
  await expect(controls).toHaveCSS("opacity", "1");
});

test("Player zones never overlap across widths", async ({ page }) => {
  await page.emulateMedia({ colorScheme: "light", reducedMotion: "reduce" });
  await page.setViewportSize({ width: 1280, height: 900 });
  await openProject(page, e2eProjectPath);
  await expect(page.getByRole("group", { name: "Player" })).toBeVisible();
  await page.evaluate(() => document.fonts.ready);
  for (const width of [320, 360, 390, 600, 900, 1100, 1280, 1440, 1920]) {
    await page.setViewportSize({ width, height: 900 });
    // The shell follows a resize a render later; measured sooner, the zones are
    // still the previous shell's.
    await expect(page.locator("html")).toHaveAttribute(
      "data-shell",
      width <= 767 ? "phone" : width <= 1194 ? "tablet" : "desktop",
    );
    const zones = await page.evaluate(() =>
      [".sys-player-left", ".sys-player-center", ".sys-player-right"].map(
        (selector) => {
          const box = document
            .querySelector(`[role="group"][aria-label="Player"] ${selector}`)
            ?.getBoundingClientRect();
          return { selector, left: box?.left ?? 0, right: box?.right ?? 0 };
        },
      ),
    );
    const [left, center, right] = zones;
    expect(left.right, `left meets center at ${width}px`).toBeLessThanOrEqual(
      center.left + 0.5,
    );
    expect(
      center.right,
      `center meets right at ${width}px`,
    ).toBeLessThanOrEqual(right.left + 0.5);
    expect(
      right.right,
      `right fits the window at ${width}px`,
    ).toBeLessThanOrEqual(width + 0.5);
  }
});

test("Player timecode total is visually hidden in a narrow Player but stays announced", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  await openProject(page, e2eProjectPath);
  const player = page.getByRole("group", { name: "Player" });
  const total = player.locator(".sys-player-total");
  await expect(total).toBeVisible();
  expect((await total.boundingBox())?.width ?? 0).toBeGreaterThan(1);
  const clock = player.locator(".sys-player-time");
  const name = await clock.getAttribute("aria-label");
  expect(name).toMatch(/\d+:\d+(\.\d+)? \/ \d+:\d+(\.\d+)?\. Go to time$/);
  const prefix = (name ?? "").replace(/\. Go to time$/, "");

  await page.setViewportSize({ width: 360, height: 900 });
  await expect(total).toBeHidden();
  await expect(clock).toHaveAttribute("aria-label", `${prefix}. Expand player`);
});

test("Go to time accepts spaced clock separators without accepting invalid ranges", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  await openProject(page, e2eProjectPath);
  const player = page.getByRole("group", { name: "Player" });
  const toggle = player.getByRole("button", { name: /Go to time$/ });
  const field = player.getByRole("textbox", { name: "Go to time" });
  const now = player.locator(".sys-player-now");

  // Existing unit input and visually spaced copied clock both seek on Enter.
  for (const [input, time] of [
    ["0m 12s", /^0?0:12(?:\.0+)?$/],
    ["0 : 18", /^0?0:18(?:\.0+)?$/],
  ] as const) {
    await toggle.click();
    await expect(field).toBeFocused();
    await field.fill(input);
    await field.press("Enter");
    await expect(field).toHaveCount(0);
    await expect(now).toHaveText(time);
    await expect(toggle).toBeFocused();
  }

  await toggle.click();
  await field.fill("0 : 60");
  await field.press("Enter");
  await expect(field).toBeFocused();
  await expect(field).toHaveAttribute("aria-invalid", "true");
  await expect(
    player.getByText("Type a time like 12:04, 12m4s or 754."),
  ).toBeVisible();
  await field.press("Escape");
  await expect(field).toHaveCount(0);
  await expect(now).toHaveText(/^0?0:18(?:\.0+)?$/);
  await expect(toggle).toBeFocused();
});

test("Go to time announces the actual fractional playhead", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openProject(page, e2eProjectPath);
  const player = page.getByRole("group", { name: "Player" });
  const toggle = player.getByRole("button", { name: /Go to time$/ });
  const field = player.getByRole("textbox", { name: "Go to time" });
  const now = player.locator(".sys-player-now");
  const live = player.locator(".sys-player-time-field [aria-live=polite]");
  for (const [input, clock, announcement] of [
    ["0:12", "00:12.000", "Moved to 0:12."],
    ["0:12.5", "00:12.500", "Moved to 0:12.5."],
    ["12.5", "00:12.500", "Moved to 0:12.5.\u00a0"],
    ["99:00", "01:00.000", "Moved to 1:00, the end."],
  ] as const) {
    await toggle.focus();
    await page.keyboard.press("Enter");
    await expect(field).toBeFocused();
    await field.fill(input);
    await page.keyboard.press("Enter");
    await expect(field).toHaveCount(0);
    await expect(toggle).toBeFocused();
    await expect(now).toHaveText(clock);
    expect.soft(await live.textContent()).toBe(announcement);
  }
});

for (const { cell, theme, reducedMotion } of withAppearance([
  { width: 390, rootFont: 32 },
  { width: 390, rootFont: 32 },
  { width: 320, rootFont: 32 },
  { width: 320, rootFont: 32 },
  { width: 390, rootFont: 16 },
  { width: 820, rootFont: 32 },
] as const)) {
  test.describe(`Expanded Go to time at ${cell.width}px root${cell.rootFont} ${theme}`, () => {
    test.use({
      viewport: { width: cell.width, height: 800 },
      reducedMotion: reducedMotion ? "reduce" : "no-preference",
    });
    test("keeps the error hint readable without moving the focused field", async ({
      page,
    }, info) => {
      await openProject(page, e2eProjectPath);
      await setTheme(page, theme);
      await page.locator("html").evaluate((html, px) => {
        html.style.fontSize = `${px}px`;
      }, cell.rootFont);
      const player = await expandPlayer(page);
      const toggle = player.getByRole("button", { name: /Go to time$/ });
      const field = player.getByRole("textbox", { name: "Go to time" });
      await toggle.focus();
      await toggle.press("Enter");
      await expect(field).toBeFocused();
      await field.fill("0 : 60");
      await page.evaluate(() => document.fonts.ready);
      await settleAnimations(player, { subtree: true });
      const before = await field.boundingBox();

      await field.press("Enter");
      await expect(field).toBeFocused();
      await expect(field).toHaveAttribute("aria-invalid", "true");
      const error = player.getByText("Type a time like 12:04, 12m4s or 754.");
      await expect(error).toBeVisible();
      await page.screenshot({ path: info.outputPath("time-error.png") });
      const lines = await error.evaluate((el) => {
        const range = document.createRange();
        range.selectNodeContents(el);
        const field = el.parentElement?.querySelector("input");
        const fieldBox = field?.getBoundingClientRect();
        return Array.from(range.getClientRects()).map((rect) => ({
          fits:
            rect.left >= 0 &&
            rect.right <= innerWidth &&
            rect.top >= 0 &&
            rect.bottom <= innerHeight,
          painted: el.contains(
            document.elementFromPoint(
              (rect.left + rect.right) / 2,
              (rect.top + rect.bottom) / 2,
            ),
          ),
          clearsField: !!fieldBox && rect.bottom <= fieldBox.top,
        }));
      });
      expect(lines.length).toBeGreaterThan(0);
      expect
        .soft(
          lines.every((line) => line.fits),
          "every line fits the viewport",
        )
        .toBe(true);
      expect
        .soft(
          lines.every((line) => line.painted),
          "every line is unobscured",
        )
        .toBe(true);
      expect
        .soft(
          lines.every((line) => line.clearsField),
          "the hint does not obscure the input",
        )
        .toBe(true);
      expect(await field.boundingBox()).toEqual(before);
      await expectPageAxeClean(page, ".sys-player--expanded");

      await field.fill("0:18");
      await field.press("Enter");
      await expect(field).toHaveCount(0);
      await expect(player.locator(".sys-player-now")).toHaveText(
        /^0?0:18(?:\.0+)?$/,
      );
      await expect(toggle).toBeFocused();
      await toggle.press("Enter");
      await field.fill("0 : 60");
      await field.press("Enter");
      await expect(error).toBeVisible();
      await field.press("Escape");
      await expect(error).toHaveCount(0);
      await expect(field).toHaveCount(0);
      await expect(player.locator(".sys-player-now")).toHaveText(
        /^0?0:18(?:\.0+)?$/,
      );
      await expect(toggle).toBeFocused();
      await player.getByRole("button", { name: "Collapse player" }).click();
      await expect(player).toBeHidden();
    });
  });
}

test("compact light Player keeps Comment readable", async ({ page }) => {
  await page.setViewportSize({ width: 900, height: 800 });
  await page.emulateMedia({ colorScheme: "light", reducedMotion: "reduce" });
  await openProject(page, e2eProjectPath);
  const comment = page
    .getByRole("group", { name: "Player" })
    .getByRole("button", { name: "Comment", exact: true });
  await expect(comment).toBeVisible();
  // Measure against the button's own fill (the control paint), not the strip.
  // The Player's Comment is a quiet button: it sits on the bar, so the fill is
  // the first painted background from the button up.
  const colors = await comment.evaluate((button) => {
    let fill = "rgba(0, 0, 0, 0)";
    for (let el: Element | null = button; el; el = el.parentElement) {
      fill = getComputedStyle(el).backgroundColor;
      if (fill !== "rgba(0, 0, 0, 0)") break;
    }
    return { fill, ink: getComputedStyle(button).color };
  });
  expect(colors.fill).not.toBe("rgba(0, 0, 0, 0)");
  expect(contrastRatio(colors.ink, colors.fill)).toBeGreaterThanOrEqual(4.5);
});

test("a dialog floats on the overlay rung over a dark scrim", async ({
  page,
}) => {
  await openProject(page, e2eProjectPath);
  const raisedBy: Record<string, string> = {};
  for (const theme of ["light", "dark"] as const) {
    await setTheme(page, theme);
    raisedBy[theme] = await page.evaluate(() => {
      const probe = document.createElement("div");
      probe.style.background = "var(--color-bg-raised)";
      document.body.append(probe);
      const color = getComputedStyle(probe).backgroundColor;
      probe.remove();
      return color;
    });
  }
  await openProjectDialog(page, "palette");
  const dialog = page.getByRole("dialog", { name: "Commands and shortcuts" });
  await expect(dialog).toBeVisible();

  for (const theme of ["light", "dark"] as const) {
    await setTheme(page, theme);
    const raised = raisedBy[theme]!;
    const panel = await dialog
      .locator(".command-palette-panel")
      .evaluate((element) => {
        const style = getComputedStyle(element);
        return { background: style.backgroundColor, shadow: style.boxShadow };
      });
    const scrim = await dialog
      .locator(".command-palette-scrim")
      .evaluate((element) => getComputedStyle(element).backgroundColor);
    // Overlay never sits below raised; light mode lifts with shadow + scrim.
    expect(
      contrastRatio(panel.background, "rgb(0, 0, 0)"),
      `${theme} overlay luminance`,
    ).toBeGreaterThanOrEqual(contrastRatio(raised, "rgb(0, 0, 0)"));
    if (theme === "dark") {
      expect(panel.background).not.toBe(raised);
    }
    expect(panel.shadow).not.toBe("none");
    expect(scrim, `${theme} scrim is black`).toMatch(
      /^(?:rgba\(0, 0, 0, 0\.\d+\)|color\(srgb 0 0 0 \/ 0\.\d+\))$/,
    );
  }
});

test("primary buttons keep their fill on hover in both themes", async ({
  page,
}) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await openProject(page, e2eProjectPath);
  await expect(page.getByTestId(timelineTestIds.lane).first()).toBeVisible();
  await page.evaluate(() => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "ui-control modifier-action primary";
    button.textContent = "Approve";
    button.id = "e2e-primary-probe";
    button.style.position = "fixed";
    button.style.insetBlockStart = "4rem";
    button.style.insetInlineStart = "4rem";
    button.style.zIndex = "9999";
    document.body.appendChild(button);
  });
  const probe = page.locator("#e2e-primary-probe");
  for (const theme of ["light", "dark"] as const) {
    await setTheme(page, theme);
    await page.mouse.move(0, 0);
    const rest = await probe.evaluate(
      (el) => getComputedStyle(el).backgroundColor,
    );
    await probe.hover();
    const hover = await probe.evaluate((el) => {
      const style = getComputedStyle(el);
      return { fill: style.backgroundColor, ink: style.color };
    });
    // The generic hover wash must never replace the primary fill (#20 review).
    expect(hover.fill, theme).toBe(rest);
    expect(contrastRatio(hover.ink, hover.fill), theme).toBeGreaterThanOrEqual(
      4.5,
    );
  }
});

test("stage edges dim the lane floor at both ends, never a clip (#387)", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.emulateMedia({ colorScheme: "dark", reducedMotion: "reduce" });
  await openProject(page, e2eProjectPath);
  await expect(
    page
      .getByTestId(timelineTestIds.lane)
      .getByTestId(timelineTestIds.clip)
      .first(),
  ).toBeVisible();
  // The on-clip sample sits on the waveform: let every tile land first, so
  // the two screenshots differ only by the edges.
  await waitForWaveformsSettled(page);
  const boxes = await page.evaluate((ids) => {
    const box = (selector: string) => {
      const r = (
        document.querySelector(selector) as Element
      ).getBoundingClientRect();
      return { x: r.x, y: r.y, width: r.width, height: r.height };
    };
    return {
      start: box(".timeline-edge--start"),
      end: box(".timeline-edge--end"),
      lane: box(`[data-testid="${ids.lane}"]`),
      clip: box(`[data-testid="${ids.lane}"] [data-testid="${ids.clip}"]`),
    };
  }, timelineTestIds);
  // Clips sit inset in their lane, so its top strip is bare floor.
  const floorAt = (edge: { x: number }) => ({
    x: edge.x + 4,
    y: boxes.lane.y + 2,
    width: 8,
    height: 4,
  });
  const onClip = {
    x: Math.max(boxes.start.x, boxes.clip.x) + 4,
    y: boxes.clip.y + boxes.clip.height / 2,
    width: 8,
    height: 4,
  };
  expect(onClip.x + onClip.width).toBeLessThan(
    boxes.start.x + boxes.start.width,
  );
  const regions = [floorAt(boxes.start), floorAt(boxes.end), onClip];
  // Mean channel level of a screenshot region, decoded in the page.
  const level = (png: Buffer) =>
    page.evaluate(async (base64) => {
      const image = new Image();
      image.src = `data:image/png;base64,${base64}`;
      await image.decode();
      const canvas = document.createElement("canvas");
      canvas.width = image.width;
      canvas.height = image.height;
      const context = canvas.getContext("2d") as CanvasRenderingContext2D;
      context.drawImage(image, 0, 0);
      const { data } = context.getImageData(0, 0, image.width, image.height);
      let sum = 0;
      for (let i = 0; i < data.length; i += 4) {
        sum += data[i] + data[i + 1] + data[i + 2];
      }
      return sum / ((data.length / 4) * 3);
    }, png.toString("base64"));
  const levels = () =>
    Promise.all(
      regions.map(async (clip) => level(await page.screenshot({ clip }))),
    );
  const withEdges = await levels();
  await page.addStyleTag({ content: ".timeline-edge { display: none; }" });
  const withoutEdges = await levels();
  // Both edges darken the lane floor (tree order puts them after the lane
  // rows); the clip paints over them, so it only differs by raster noise.
  expect(withoutEdges[0] - withEdges[0]).toBeGreaterThan(2);
  expect(withoutEdges[1] - withEdges[1]).toBeGreaterThan(1);
  expect(Math.abs(withoutEdges[2] - withEdges[2])).toBeLessThan(0.5);
});

test("menu rows press in place; standalone controls sink (#389)", async ({
  page,
}) => {
  await page.setViewportSize({ width: 800, height: 844 });
  await page.emulateMedia({ reducedMotion: "no-preference" });
  await openProject(page, e2eProjectPath);
  await expect(page.getByTestId(timelineTestIds.lane).first()).toBeVisible();
  const transformWhilePressed = async (control: Locator) => {
    // Menu rows can sit below the panel's scroll fold.
    await control.scrollIntoViewIfNeeded();
    const box = await control.boundingBox();
    if (!box) {
      throw new Error("control has no box");
    }
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    await page.mouse.down();
    await settleAnimations(control);
    const transform = await control.evaluate(
      (el) => getComputedStyle(el).transform,
    );
    // Release off the control, so the press never activates it.
    await page.mouse.move(0, 0);
    await page.mouse.up();
    return transform;
  };

  // A standalone control: the Project menu button is a System header button
  // and does not sink, so the timeline's zoom control stands in.
  const trigger = page.getByRole("button", { name: "Zoom in" });
  expect(await transformWhilePressed(trigger)).not.toBe("none");

  const menu = await openProjectMenu(page);
  await settleAnimations(menu);
  expect(
    await transformWhilePressed(menu.getByRole("menuitemradio").first()),
  ).toBe("none");
});
