import { composeStories } from "@storybook/react-vite";
import { afterEach, describe, expect, it } from "vitest";
import { page, userEvent } from "vitest/browser";
import * as recordStories from "./RecordStage.stories";

const { LiveCameraVideo } = composeStories(recordStories);

const PHONES = [
  [320, 640],
  [375, 667],
  [390, 844],
] as const;

let mounted: HTMLElement[] = [];

afterEach(() => {
  for (const el of mounted) el.remove();
  mounted = [];
  document.documentElement.removeAttribute("data-shell");
  document.documentElement.style.removeProperty("--frame-bottom-chrome");
});

function found<T extends Element>(selector: string): T {
  const el = document.querySelector<T>(selector);
  if (!el) throw new Error(`missing ${selector}`);
  return el;
}

/** The record stage in its frame, with the floating Video button beside it. */
async function openRoom(width: number, height: number) {
  await page.viewport(width, height);
  const html = document.documentElement;
  if (width <= 767) html.dataset.shell = "phone";
  // No tab bar or Player here: the frame ends at the viewport's foot.
  html.style.setProperty("--frame-bottom-chrome", "0px");
  const frame = document.createElement("div");
  frame.id = "storybook-root";
  frame.className = "stage-frame";
  frame.style.blockSize = `${height}px`;
  const studio = document.createElement("aside");
  studio.className = "video-studio-host";
  studio.innerHTML = '<button type="button" class="ui-control">Video</button>';
  document.body.append(frame, studio);
  mounted = [frame, studio];
  await LiveCameraVideo.run({
    canvasElement: frame,
    globals: { theme: "light" },
  });
  await document.fonts.ready;
  return page
    .getByRole("button", { name: /Camera video/ })
    .element() as HTMLElement;
}

/** Whether a press on the element's middle reaches it. */
function reachable(el: Element): boolean {
  const r = el.getBoundingClientRect();
  const top = document.elementFromPoint(
    r.left + r.width / 2,
    r.top + r.height / 2,
  );
  return !!top && el.contains(top);
}

function meets(a: DOMRect, b: DOMRect): boolean {
  return (
    a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom
  );
}

function textRects(root: Element): DOMRect[] {
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  const rects: DOMRect[] = [];
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    const range = document.createRange();
    range.selectNodeContents(node);
    rects.push(...range.getClientRects());
  }
  return rects;
}

const dockButton = (name: RegExp) =>
  page
    .getByRole("group", { name: "Recording controls" })
    .getByRole("button", { name })
    .element();

function expectClearOfVideoButton(el: Element) {
  const video = found(".video-studio-host > button").getBoundingClientRect();
  expect(meets(video, el.getBoundingClientRect())).toBe(false);
}

describe("the camera video strip on a phone", () => {
  for (const [width, height] of PHONES) {
    it(`keeps the dock's controls reachable with its sheet open at ${width}x${height}`, async () => {
      await userEvent.click(await openRoom(width, height));
      const sheet = found(".bottom-sheet.sys-room-video");
      await expect
        .poll(() => sheet.getAnimations().length, { timeout: 4000 })
        .toBe(0);
      const dockTop = found(".sys-room-view-dock").getBoundingClientRect().top;
      await expect
        .poll(() => sheet.getBoundingClientRect().bottom)
        .toBeLessThanOrEqual(dockTop + 1);
      for (const name of [/^Stop|^Record/, /^Mute/, /^More/]) {
        expect(reachable(dockButton(name)), String(name)).toBe(true);
      }
      const video = found(".video-studio-host > button");
      for (const rect of textRects(sheet)) {
        const hit = document.elementFromPoint(
          rect.left + rect.width / 2,
          rect.top + rect.height / 2,
        );
        expect(hit === video).toBe(false);
      }
    });

    it(`scrolls its sheet with the arrow keys at ${width}x${height}`, async () => {
      const toggle = await openRoom(width, height);
      toggle.focus();
      await userEvent.keyboard("{Enter}");
      const body = found<HTMLElement>(".stage-host-record-video-body");
      await expect.poll(() => document.activeElement).toBe(body);
      const scroller = body.closest<HTMLElement>(".sys-sheet-scroll");
      if (!scroller) throw new Error("missing scroller");
      expect(scroller.scrollHeight).toBeGreaterThan(scroller.clientHeight);
      await userEvent.keyboard("{ArrowDown}");
      await expect.poll(() => scroller.scrollTop).toBeGreaterThan(0);
      await userEvent.keyboard("{Escape}");
      await expect.poll(() => document.activeElement).toBe(toggle);
    });

    it(`keeps the strip reachable with its focus ring inside at ${width}x${height}`, async () => {
      const toggle = await openRoom(width, height);
      expect(reachable(toggle)).toBe(true);
      await userEvent.tab();
      toggle.focus();
      const style = getComputedStyle(toggle);
      expect(style.outlineStyle).toBe("solid");
      expect(Number.parseFloat(style.outlineOffset)).toBeLessThanOrEqual(
        -Number.parseFloat(style.outlineWidth),
      );
      expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(width);
    });
  }
});

describe("the closed camera video strip on a short or landscape phone", () => {
  for (const [width, height] of [[320, 568], ...PHONES, [667, 375]] as const) {
    it(`shares the Comments bar's row and costs the room no height at ${width}x${height}`, async () => {
      const toggle = await openRoom(width, height);
      const peek = found(".sys-room-view-peek").getBoundingClientRect();
      const strip = toggle.getBoundingClientRect();
      expect(strip.top).toBeLessThan(peek.bottom);
      expect(strip.left).toBeGreaterThanOrEqual(peek.right - 1);
      expectClearOfVideoButton(toggle);
      const layout = () => [
        found(".sys-room-view-dock").getBoundingClientRect().top,
        found(".sys-room-view-body").getBoundingClientRect().height,
      ];
      const before = layout();
      found<HTMLElement>(".stage-host-record-video").style.display = "none";
      expect(layout()).toEqual(before);
    });
  }

  it("opens a landscape sheet beside the dock", async () => {
    await userEvent.click(await openRoom(667, 375));
    const sheet = found(".bottom-sheet.sys-room-video");
    const dock = found(".sys-room-view-dock").getBoundingClientRect();
    await expect
      .poll(() => sheet.getBoundingClientRect().right)
      .toBeLessThanOrEqual(dock.left + 1);
  });
});

/** Whether a press on the middle and toward each edge reaches the element. */
function pressable(el: Element): boolean {
  const r = el.getBoundingClientRect();
  return [
    [0.5, 0.5],
    [0.5, 0.2],
    [0.2, 0.5],
    [0.8, 0.5],
    [0.5, 0.8],
  ].every(([x = 0, y = 0]) =>
    el.contains(
      document.elementFromPoint(r.left + r.width * x, r.top + r.height * y),
    ),
  );
}

describe("a phone room with no height left for its tiles", () => {
  // In a real take at 320x568 the arrival notice and the target chip leave the
  // tiles only a few pixels; a taller notice stands in for them here.
  it("keeps the tiles off the foot row and the room still at 320x568", async () => {
    const toggle = await openRoom(320, 568);
    const body = found(".sys-room-view-body");
    const filler = document.createElement("p");
    filler.style.margin = "0";
    filler.style.flex = "none";
    filler.style.blockSize = `${body.getBoundingClientRect().height - 4}px`;
    found(".stage-host-record-notices").append(filler);

    const room = found<HTMLElement>(".sys-room-view");
    expect(room.scrollHeight).toBeLessThanOrEqual(room.clientHeight);
    expect(pressable(toggle)).toBe(true);
    expect(pressable(found(".sys-room-view-peek"))).toBe(true);
    for (const name of [/^Stop|^Record/, /^Mute/, /^More/]) {
      expect(pressable(dockButton(name)), String(name)).toBe(true);
    }
    const label = page
      .getByRole("group", { name: "Recording controls" })
      .getByText("More", { exact: true })
      .element();
    expect(reachable(label)).toBe(true);
  });
});

describe("the camera video strip on a wider screen", () => {
  it("keeps the dock still when the line under the room grows", async () => {
    await openRoom(820, 1180);
    const stop = dockButton(/^Stop|^Record/);
    const at = stop.getBoundingClientRect().top;
    found(".stage-host-record-video-line > span:last-child").textContent =
      "Still to send: Alexandra Okonkwo, Sebastian Villanueva, Bartholomew Lindqvist, Maximiliana Featherstonehaugh";
    expect(stop.getBoundingClientRect().top).toBe(at);
  });

  it("keeps the dock still while the open panel's lines come and go", async () => {
    const toggle = await openRoom(1280, 800);
    toggle.focus();
    await userEvent.keyboard("{Enter}");
    const panel = found<HTMLElement>(".stage-host-record-video-panel");
    const stop = dockButton(/^Stop|^Record/);
    const at = stop.getBoundingClientRect().top;
    for (const child of [...panel.children]) {
      (child as HTMLElement).style.display = "none";
      expect(stop.getBoundingClientRect().top).toBe(at);
    }
  });

  it("opens its panel in line and scrolls it from the focused toggle", async () => {
    const toggle = await openRoom(1280, 800);
    toggle.focus();
    await userEvent.keyboard("{Enter}");
    const panel = found<HTMLElement>(".stage-host-record-video-panel");
    expect(document.querySelector(".bottom-sheet")).toBeNull();
    expect(panel.getBoundingClientRect().bottom).toBeLessThanOrEqual(800);
    for (const name of [/^Stop|^Record/, /^Mute/, /^More/]) {
      expect(reachable(dockButton(name)), String(name)).toBe(true);
    }
    const last = panel.lastElementChild as HTMLElement;
    const below = () =>
      last.getBoundingClientRect().bottom -
      panel.getBoundingClientRect().bottom;
    expect(below()).toBeGreaterThan(0);
    await userEvent.keyboard("{End}");
    expect(below()).toBeLessThanOrEqual(0);
    await userEvent.keyboard("{Home}");
    expect(panel.scrollTop).toBe(0);
  });
});
