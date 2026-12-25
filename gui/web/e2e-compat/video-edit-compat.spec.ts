import { devices, expect, type Page, test } from "@playwright/test";
import { openHostProject } from "../e2e/overlayReachability";
import { openPhoneTimeline } from "../e2e/phoneTimeline";
import type { ProgramView } from "../src/types/project.generated";
import {
  DEFAULT_STUDIO_PROGRAM,
  enableVideoCapabilityAndStubApi,
} from "./videoStudioFixtures";

// The phone's viewport and touch, without its engine: each project pins its own.
const { defaultBrowserType: _engine, ...phone } = devices["iPhone 13"];

const SHOW: ProgramView = {
  ...DEFAULT_STUDIO_PROGRAM,
  overlays: [
    {
      id: "ov-1",
      kind: "lower_third",
      label: "Host",
      start: 1,
      end: 3,
      row: 0,
      source_start: 0,
    },
  ],
};

const OPEN_WINDOW = "Open the picture in its own window";
const PUT_BACK = "Put the picture back";

const picture = (page: Page) => page.getByRole("region", { name: "Picture" });
const stage = (page: Page) => page.locator(".video-monitor-stage");

/**
 * Chromium never ends a request of a window opened without an address while
 * Playwright routes any request, so there the styles are put in here. Without
 * routes its links load, as WebKit's do here.
 */
async function giveStyles(page: Page, view: Page) {
  const styles = await page.evaluate(async () => {
    const links = document.querySelectorAll<HTMLLinkElement>(
      'link[rel="stylesheet"]',
    );
    return Promise.all(
      [...links].map(async (link) => (await fetch(link.href)).text()),
    );
  });
  await view.evaluate((texts) => {
    for (const text of texts) {
      const style = document.createElement("style");
      style.textContent = text;
      document.head.append(style);
    }
  }, styles);
}

async function openPictureWindow(page: Page): Promise<Page> {
  const opened = page.waitForEvent("popup");
  await picture(page).getByRole("button", { name: OPEN_WINDOW }).click();
  const view = await opened;
  if (page.context().browser()?.browserType().name() === "chromium") {
    await giveStyles(page, view);
  }
  await expect(stage(view)).toBeVisible();
  await expect(stage(page)).toHaveCount(0);
  return view;
}

/** How wide the picture is for its height, and whether it reaches an edge of its window. */
async function pictureFit(view: Page) {
  return stage(view).evaluate((el) => {
    const { width, height } = el.getBoundingClientRect();
    const { innerWidth, innerHeight } =
      el.ownerDocument.defaultView ?? globalThis;
    return {
      shape: Math.round((width / height) * 100) / 100,
      fills:
        Math.abs(width - innerWidth) <= 1 ||
        Math.abs(height - innerHeight) <= 1,
      fits: width <= innerWidth + 1 && height <= innerHeight + 1,
    };
  });
}

test.describe("video in Edit across browsers", () => {
  test("opens the show's picture in its own window, takes keys there, and comes back on Chromium and WebKit", async ({
    page,
  }) => {
    const pageErrors: Error[] = [];
    page.on("pageerror", (error) => pageErrors.push(error));
    await enableVideoCapabilityAndStubApi(page, { programVideo: SHOW });
    await openHostProject(page);
    await expect(stage(page)).toBeVisible();

    const view = await openPictureWindow(page);
    await expect(view).toHaveTitle(/^Picture/);
    await expect
      .poll(() => pictureFit(view))
      .toEqual({ shape: 1.78, fills: true, fits: true });
    await view.setViewportSize({ width: 500, height: 700 });
    await expect
      .poll(() => pictureFit(view))
      .toEqual({ shape: 1.78, fills: true, fits: true });

    // Edit keeps the cameras, and its keys work in the window.
    const angles = page.getByRole("group", { name: "Camera angle strip" });
    const guest = angles.getByRole("button", { name: /^Guest camera/ });
    await view.bringToFront();
    await view.keyboard.down("Alt");
    await view.keyboard.down("Digit2");
    await expect(guest).toContainText("Preview");
    await view.keyboard.up("Digit2");
    await view.keyboard.up("Alt");
    await expect(guest).not.toContainText("Preview");
    const play = page.getByRole("button", { name: "Play", exact: true });
    await expect(play).toBeVisible();
    await view.keyboard.press("Space");
    await expect(
      page.getByRole("button", { name: "Pause", exact: true }),
    ).toBeVisible();
    await view.keyboard.press("Space");
    await expect(play).toBeVisible();

    const closed = view.waitForEvent("close");
    await picture(page).getByRole("button", { name: PUT_BACK }).click();
    await closed;
    await expect(stage(page)).toBeVisible();

    // Closing it brings the picture back as well.
    const again = await openPictureWindow(page);
    await again.close();
    await expect(stage(page)).toBeVisible();

    // A reload empties the window, so it closes.
    const third = await openPictureWindow(page);
    const gone = third.waitForEvent("close");
    await third.evaluate(() => window.location.reload()).catch(() => undefined);
    await gone;
    await expect(stage(page)).toBeVisible();
    expect(pageErrors).toEqual([]);
  });

  test("moves and trims an overlay on the timeline with the mouse on Chromium and WebKit", async ({
    page,
  }) => {
    const pageErrors: Error[] = [];
    page.on("pageerror", (error) => pageErrors.push(error));
    const stub = await enableVideoCapabilityAndStubApi(page, {
      programVideo: SHOW,
      initialOverlays: [
        {
          id: "ov-1",
          kind: "lower_third",
          start_sec: 1,
          end_sec: 3,
          duration_sec: 2,
          ref: "speaker-1",
          z: 0,
          display_name: "Host",
        },
      ],
    });
    await openHostProject(page);

    const shots = page.getByRole("group", { name: "Camera shots" });
    await expect(shots.getByRole("button").first()).toBeVisible();
    const overlay = page
      .getByRole("group", { name: "Overlays" })
      .getByRole("button", { name: /Host/ })
      .first();
    await expect(overlay).toBeVisible();
    const drag = async (fromX: number, y: number, byX: number) => {
      await page.mouse.move(fromX, y);
      await page.mouse.down();
      await page.mouse.move(fromX + byX / 2, y, { steps: 4 });
      await page.mouse.move(fromX + byX, y, { steps: 4 });
      await page.mouse.up();
    };

    const directorNote = page.getByText(/Director made/);
    await expect(directorNote).toBeVisible();
    const before = await overlay.boundingBox();
    if (!before) throw new Error("The overlay has no box");
    const y = before.y + before.height / 2;
    // Two seconds are as wide as the overlay itself.
    await drag(before.x + before.width / 2, y, before.width);
    await expect.poll(() => stub.overlayCommandCalls.length).toBe(1);
    const [move] = stub.overlayCommandCalls;
    expect(move).toMatchObject({
      type: "MoveOverlay",
      payload: { overlay_id: "ov-1" },
    });
    expect(Number(move?.payload.start)).toBeGreaterThan(2);
    expect(Number(move?.payload.start)).toBeLessThan(4);

    await page.reload();
    await expect(overlay).toBeVisible();
    await expect(directorNote).toBeVisible();
    const again = await overlay.boundingBox();
    if (!again) throw new Error("The overlay has no box");
    await drag(again.x + again.width - 2, y, again.width / 2);
    await expect.poll(() => stub.overlayCommandCalls.length).toBe(2);
    expect(stub.overlayCommandCalls[1]).toMatchObject({
      type: "TrimOverlay",
      payload: { overlay_id: "ov-1" },
    });
    expect(pageErrors).toEqual([]);
  });

  test("changes a shot's camera from the timeline, and frames a shot by dragging the crop on Chromium and WebKit", async ({
    page,
  }) => {
    const pageErrors: Error[] = [];
    page.on("pageerror", (error) => pageErrors.push(error));
    const stub = await enableVideoCapabilityAndStubApi(page, {
      programVideo: SHOW,
    });
    await openHostProject(page);

    const shot = page
      .getByRole("group", { name: "Camera shots" })
      .getByRole("button")
      .first();
    await shot.click();
    await page.keyboard.press("2");
    await expect.poll(() => stub.shotCommandCalls.length).toBe(1);
    expect(stub.shotCommandCalls[0]).toMatchObject({
      type: "SetShotAngle",
      payload: { shot_id: "shot-1", cam: "cam-b" },
    });

    await page.getByRole("button", { name: "Video", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Video studio" });
    await dialog.getByRole("tab", { name: "Reframe", exact: true }).click();
    const reframe = dialog.getByRole("region", {
      name: "Video reframe and captions",
    });
    await reframe
      .getByRole("group", { name: "Reframe aspect" })
      .getByRole("button", { name: "9:16", exact: true })
      .click();
    const crop = reframe.locator(".video-reframe-crop-box");
    await expect(crop).toHaveAttribute("data-movable", "true");
    await crop.scrollIntoViewIfNeeded();
    const dragCrop = async (byX: number) => {
      const box = await crop.boundingBox();
      if (!box) throw new Error("The crop has no box");
      const x = box.x + box.width / 2;
      const y = box.y + box.height / 4;
      await page.mouse.move(x, y);
      await page.mouse.down();
      await page.mouse.move(x + byX, y, { steps: 5 });
      await page.mouse.up();
    };
    await dragCrop(40);
    await expect.poll(() => stub.shotCommandCalls.length).toBe(2);
    const framed = stub.shotCommandCalls[1];
    expect(framed).toMatchObject({
      type: "SetShotFraming",
      payload: { shot_id: "shot-1", framing: { aspect: "9:16" } },
    });
    const { cx } = framed?.payload.framing as { readonly cx: number };
    expect(cx).toBeGreaterThan(0.5);

    await page.keyboard.down("Shift");
    await dragCrop(-40);
    await page.keyboard.up("Shift");
    await expect.poll(() => stub.framingCommandCalls.length).toBe(1);
    expect(stub.framingCommandCalls[0]?.payload).toMatchObject({
      camera_id: "cam-a",
    });
    expect(pageErrors).toEqual([]);
  });

  test.describe("on a phone", () => {
    test.use(phone);

    test("gives shots and overlays on the timeline the touch floor on Chromium and WebKit", async ({
      page,
    }) => {
      await enableVideoCapabilityAndStubApi(page, { programVideo: SHOW });
      await openHostProject(page);
      await openPhoneTimeline(page);
      for (const row of ["Camera shots", "Overlays"]) {
        const item = page
          .getByRole("group", { name: row })
          .getByRole("button")
          .first();
        await expect(item).toBeVisible();
        const box = await item.boundingBox();
        expect(box?.height, row).toBeGreaterThanOrEqual(44);
      }
    });
  });
});
