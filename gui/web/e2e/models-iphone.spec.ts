import { expect, type Locator, type Page, test } from "@playwright/test";
import { chooseHomeMenuItem, openHome } from "./home";
import {
  expectNoHorizontalScroll,
  expectTouchTargets,
  type ModelRow,
  mockBootstrap,
  prepare,
  row,
  runningJob,
  shot,
} from "./modelsMock";
import { setRootFontSize } from "./rootFontSize";

/** The Models sheet and Home Setup card on an iPhone host (whisper.cpp), at phone width and under text zoom. */

const PHONE_WHISPER: ModelRow = {
  id: "whisper",
  label: "Whisper",
  purpose: "transcription",
  tier: "required",
  model: "small.en-q5_1",
  size: "190 MB",
  size_bytes: 190_098_681,
  state: "missing",
};
const PHONE_CATALOG = [
  {
    id: "small.en-q5_1",
    label: "Recommended",
    size: "190 MB",
    description: "Better accuracy; uses more storage and memory. English only.",
  },
  {
    id: "base.en-q5_1",
    label: "Less accurate",
    size: "60 MB",
    description:
      "Smaller download; expect more errors on fast or overlapping speech. English only.",
  },
];
const PHONE_HOST = {
  name: "ios",
  can_spawn_processes: false,
  loopback_is_trusted: false,
  media_tools: "in_process",
  transcription: "whisper_cpp",
  folder_picker: false,
  video: false,
};

/** The desktop mock, with its status answered as an iPhone host with the two whisper variants. */
async function mockIphone(page: Page): Promise<void> {
  await mockBootstrap(page, { rows: [PHONE_WHISPER] });
  await page.route(
    (url) => url.pathname === "/api/bootstrap/status",
    async (route) => {
      const variant =
        new URL(route.request().url()).searchParams.get("whisper_model") ??
        "small.en-q5_1";
      const chosen = PHONE_CATALOG.find((c) => c.id === variant)!;
      await route.fulfill({
        json: {
          ready: false,
          cdn_base: false,
          whisper_model: variant,
          whisper_models: PHONE_CATALOG,
          host: PHONE_HOST,
          tools: {
            ffmpeg: { state: "installed", source: "bundled", hint: null },
          },
          models: [
            {
              ...PHONE_WHISPER,
              model: variant,
              size: chosen.size,
              size_bytes: variant === "base.en-q5_1" ? 59_721_011 : 190_098_681,
            },
          ],
        },
      });
    },
  );
}

/** `inner` lies inside `outer` on the inline axis, to within a pixel. */
async function expectInside(inner: Locator, outer: Locator): Promise<void> {
  const [i, o] = await Promise.all([inner.boundingBox(), outer.boundingBox()]);
  expect(i).not.toBeNull();
  expect(o).not.toBeNull();
  expect(i!.x).toBeGreaterThanOrEqual(o!.x - 1);
  expect(i!.x + i!.width).toBeLessThanOrEqual(o!.x + o!.width + 1);
}

/** No descendant text is clipped by, or spills out of, `button`. */
async function expectNoClippedText(button: Locator): Promise<void> {
  const clipped = await button.evaluate((el) => {
    const box = el.getBoundingClientRect();
    return {
      scroll: el.scrollWidth - el.clientWidth,
      spill: [...el.querySelectorAll("span")].filter((s) => {
        const r = s.getBoundingClientRect();
        return r.left < box.left - 1 || r.right > box.right + 1;
      }).length,
    };
  });
  expect(clipped.scroll).toBeLessThanOrEqual(0);
  expect(clipped.spill).toBe(0);
}

const SIZES = [
  { name: "390x844", width: 390, height: 844, fontPx: null },
  { name: "320x568-200pct", width: 320, height: 568, fontPx: 32 },
] as const;

for (const size of SIZES) {
  test.describe(`models iphone ${size.name}`, () => {
    test.use({
      viewport: { width: size.width, height: size.height },
      hasTouch: true,
      isMobile: true,
      deviceScaleFactor: 2,
    });

    test("Models sheet offers Recommended and Less accurate, fitted, with the description note", async ({
      page,
    }) => {
      await prepare(page, "light", false);
      await mockIphone(page);
      await openHome(page, { dismissSetup: false });
      if (size.fontPx) await setRootFontSize(page, size.fontPx);
      const setup = page.getByRole("region", { name: "Get ShareCut ready" });
      await setup.getByRole("button", { name: "Choose…" }).click();
      const dialog = page.getByRole("dialog", { name: "Models" });
      await expect(dialog).toBeVisible();
      const group = dialog.getByRole("group", { name: "Size" });
      const indent = await dialog
        .locator(".sys-need-extra")
        .first()
        .evaluate((el) =>
          Number.parseFloat(getComputedStyle(el).paddingInlineStart),
        );
      if (size.fontPx) expect(indent).toBe(0);
      else expect(indent).toBeGreaterThan(0);
      const recommended = group.getByRole("button", {
        name: "Recommended 190 MB",
      });
      const less = group.getByRole("button", { name: "Less accurate 60 MB" });
      await expect(recommended).toBeVisible();
      await expect(less).toBeVisible();
      await expect(recommended).toHaveAttribute("aria-pressed", "true");
      await expect(less).toHaveAttribute("aria-pressed", "false");
      await expect(group.getByRole("button")).toHaveCount(2);

      const note = dialog.locator(".sys-size-note");
      await expect(note).toBeVisible();
      await expect(note).toContainText("Better accuracy");
      await expect(group).toHaveAccessibleDescription(
        PHONE_CATALOG[0].description,
      );

      for (const button of [recommended, less]) {
        await expectInside(button, group);
        await expectInside(button, dialog);
        await expectNoClippedText(button);
      }
      await expectInside(note, dialog);
      await expectNoHorizontalScroll(page);
      await expectTouchTargets(dialog);
      await shot(page, size.name, "light", "iphone-models-recommended");

      await less.click();
      await expect(less).toHaveAttribute("aria-pressed", "true");
      await expect(recommended).toHaveAttribute("aria-pressed", "false");
      await expect(note).toContainText("Smaller download");
      await expect(note).not.toContainText("Better accuracy");
      await expect(group).toHaveAccessibleDescription(
        PHONE_CATALOG[1].description,
      );
      await expectInside(less, group);
      await expectNoClippedText(less);
      await expectNoHorizontalScroll(page);
      await shot(page, size.name, "light", "iphone-models-less-accurate");
    });

    test("Home Setup card speaks of this iPhone, not a computer", async ({
      page,
    }) => {
      await prepare(page, "light", false);
      await mockIphone(page);
      await openHome(page, { dismissSetup: false });
      if (size.fontPx) await setRootFontSize(page, size.fontPx);
      const setup = page.getByRole("region", { name: "Get ShareCut ready" });
      await expect(setup).toContainText(
        "Transcription runs on this iPhone. One download, about 190 MB.",
      );
      await expect(setup).not.toContainText(/computer/i);
      await expectNoHorizontalScroll(page);
      await shot(page, size.name, "light", "iphone-setup-card");
    });
  });
}

async function openBusyModels(page: Page, theme: "light" | "dark") {
  await prepare(page, theme, true);
  await mockBootstrap(page, { job: runningJob(["whisper"]) });
  await openHome(page, { dismissSetup: false });
  await chooseHomeMenuItem(page, "Settings");
  await page
    .getByRole("dialog", { name: "Settings" })
    .getByRole("button", { name: "Models" })
    .click();
  const dialog = page.getByRole("dialog", { name: "Models" });
  await expect(dialog).toBeVisible();
  return dialog;
}

async function pickerTops(dialog: Locator): Promise<number[]> {
  const buttons = dialog
    .getByRole("group", { name: "Size" })
    .getByRole("button");
  await expect(buttons).toHaveCount(3);
  return buttons.evaluateAll((els) =>
    els.map((el) => Math.round(el.getBoundingClientRect().top)),
  );
}

async function expectSelectedCue(dialog: Locator): Promise<void> {
  const group = dialog.getByRole("group", { name: "Size" });
  const read = (name: RegExp) =>
    group.getByRole("button", { name }).evaluate((el) => {
      const s = getComputedStyle(el);
      return {
        shadow: s.boxShadow,
        outline: `${s.outlineStyle} ${s.outlineWidth}`,
        border: `${s.borderTopStyle} ${s.borderTopWidth}`,
        weight: s.fontWeight,
        decoration: s.textDecorationLine,
      };
    });
  const selected = await read(/^Best/);
  const other = await read(/^Fast/);
  expect(selected).not.toEqual(other);
}

async function expectListRowDownloading(dialog: Locator): Promise<void> {
  const transcription = row(dialog, "Transcription");
  const bar = transcription.locator(".sys-status-bar");
  await expect(bar).toBeVisible();
  const box = await bar.boundingBox();
  expect(box?.width ?? 0).toBeGreaterThan(20);
  expect(box?.height ?? 0).toBeGreaterThan(0);
  const fill = await bar
    .locator("span")
    .evaluate((el) => el.getBoundingClientRect().width);
  expect(fill).toBeGreaterThan(0);
  const cancel = transcription.getByRole("button", {
    name: "Cancel Transcription download",
  });
  await expect(cancel).toBeVisible();
  expect(await cancel.innerText()).toMatch(/Cancel/);
}

test.describe("models sheet picker, bar and Cancel at 390 touch (#4025)", () => {
  test.use({
    viewport: { width: 390, height: 844 },
    hasTouch: true,
    isMobile: true,
    deviceScaleFactor: 2,
  });

  test("Fast, Balanced and Best share one row, wrap at 32px text, and the row shows its bar and Cancel (light)", async ({
    page,
  }) => {
    const dialog = await openBusyModels(page, "light");
    const tops = await pickerTops(dialog);
    expect(new Set(tops).size).toBe(1);
    await expectListRowDownloading(dialog);
    await expectSelectedCue(dialog);
    await expectNoHorizontalScroll(page);
    await setRootFontSize(page, 32);
    const large = await pickerTops(dialog);
    expect(new Set(large).size).toBeGreaterThan(1);
    await expectNoHorizontalScroll(page);
  });

  test("the selected size differs from the others by more than fill (dark)", async ({
    page,
  }) => {
    const dialog = await openBusyModels(page, "dark");
    await expectSelectedCue(dialog);
    await expectListRowDownloading(dialog);
  });
});

async function expectPickerFits(page: Page, dialog: Locator): Promise<void> {
  const group = dialog.getByRole("group", { name: "Size" });
  const buttons = group.getByRole("button");
  await expect(buttons).toHaveCount(3);
  for (let i = 0; i < 3; i++) {
    await expectInside(buttons.nth(i), group);
    await expectInside(buttons.nth(i), dialog);
    await expectNoClippedText(buttons.nth(i));
  }
  await expectNoHorizontalScroll(page);
}

const DIALOG_HOSTS = [
  { name: "820 touch", width: 820, height: 1180, touch: true },
  { name: "1280 mouse", width: 1280, height: 800, touch: false },
] as const;

for (const host of DIALOG_HOSTS) {
  test.describe(`models Dialog host at ${host.name} (#4025)`, () => {
    test.use({
      viewport: { width: host.width, height: host.height },
      hasTouch: host.touch,
      isMobile: host.touch,
    });

    test("the picker fits its Dialog at 32px root text with no horizontal overflow", async ({
      page,
    }) => {
      const dialog = await openBusyModels(page, "light");
      await expectPickerFits(page, dialog);
      await setRootFontSize(page, 32);
      await expectPickerFits(page, dialog);
      await expectListRowDownloading(dialog);
      await shot(
        page,
        `models-${host.name.replace(" ", "-")}-32px`,
        "light",
        "busy",
      );
    });
  });
}

test.describe("models sheet selected size in forced colors (#4025)", () => {
  test.use({
    viewport: { width: 390, height: 844 },
    hasTouch: true,
    isMobile: true,
    forcedColors: "active",
  });

  test("the selected size keeps a visible border cue", async ({ page }) => {
    const dialog = await openBusyModels(page, "light");
    const group = dialog.getByRole("group", { name: "Size" });
    const edge = (name: RegExp) =>
      group.getByRole("button", { name }).evaluate((el) => {
        const s = getComputedStyle(el);
        return {
          style: s.borderBlockEndStyle,
          width: Number.parseFloat(s.borderBlockEndWidth),
          color: s.borderBlockEndColor,
        };
      });
    const selected = await edge(/^Best/);
    const other = await edge(/^Fast/);
    expect(selected.style).toBe("solid");
    expect(selected.width).toBeGreaterThan(other.width);
    expect(selected.color).not.toBe(other.color);
    await shot(page, "models-390-touch", "forced", "busy");
  });
});

test.describe("models sheet picker on a laptop at 16px text (#4025)", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("keeps its flex basis, nowrap track and zero minimum", async ({
    page,
  }) => {
    const dialog = await openBusyModels(page, "light");
    expect(
      await page.evaluate(() => matchMedia("(pointer: coarse)").matches),
    ).toBe(false);
    const metrics = await dialog
      .getByRole("group", { name: "Size" })
      .evaluate((group) => {
        const button = group.querySelector("button") as HTMLElement;
        const b = getComputedStyle(button);
        const g = getComputedStyle(group);
        return {
          wrap: g.flexWrap,
          basis: b.flexBasis,
          grow: b.flexGrow,
          minInline: b.minInlineSize,
          direction: b.flexDirection,
          nowrap: b.whiteSpace,
        };
      });
    expect(metrics).toEqual({
      wrap: "nowrap",
      basis: "0px",
      grow: "1",
      minInline: "0px",
      direction: "column",
      nowrap: "nowrap",
    });
    const tops = await pickerTops(dialog);
    expect(new Set(tops).size).toBe(1);
  });
});
