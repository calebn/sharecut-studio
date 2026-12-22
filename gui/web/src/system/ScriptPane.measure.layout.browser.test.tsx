import { createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it } from "vitest";
import { page } from "vitest/browser";
import { ScriptPane } from "./ScriptPane";
import { SCRIPT_TURNS } from "./scriptFixtures";

let host: HTMLElement | undefined;
let root: Root | undefined;

afterEach(() => {
  root?.unmount();
  host?.remove();
  root = undefined;
  host = undefined;
  document.documentElement.removeAttribute("data-theme");
  document.documentElement.style.fontSize = "";
});

const frame = () => new Promise((resolve) => requestAnimationFrame(resolve));

interface Options {
  muted?: boolean;
  rootPx?: number;
  speakerName?: string;
}

async function render(width: number, options: Options = {}) {
  if (options.rootPx) {
    document.documentElement.style.fontSize = `${options.rootPx}px`;
  }
  host = document.createElement("div");
  host.style.cssText = `inline-size:${width}px;block-size:34rem;`;
  document.body.appendChild(host);
  root = createRoot(host);
  const turns = SCRIPT_TURNS.map((turn, i) => ({
    ...turn,
    ...(i === 0 && options.speakerName
      ? { speaker: { ...turn.speaker, name: options.speakerName } }
      : {}),
    ...(options.muted ? { trackMuted: true as const } : {}),
  }));
  root.render(
    createElement(ScriptPane, {
      turns,
      layout: "desktop",
      onSelect: () => {},
      onSpeaker: () => {},
    }),
  );
  await document.fonts.ready;
  await frame();
  await frame();
  const body = host.querySelector<HTMLElement>(".sys-script-body");
  const turn = host.querySelector<HTMLElement>(".sys-script-turn");
  const margin = host.querySelector<HTMLElement>(".sys-script-margin");
  const text = host.querySelector<HTMLElement>(".sys-script-text");
  const avatar = host.querySelector<HTMLElement>(
    ".sys-script-speaker svg, .sys-script-speaker [class*=avatar]",
  );
  if (!body || !turn || !margin || !text)
    throw new Error("The turn is missing");
  const bodyBox = body.getBoundingClientRect();
  const probe = document.createElement("span");
  probe.style.cssText = "display:inline-block;inline-size:68ch;";
  body.appendChild(probe);
  const measure = probe.getBoundingClientRect().width;
  probe.remove();
  const gutter = Number.parseFloat(
    getComputedStyle(turn).gridTemplateColumns.split(" ")[0] ?? "0",
  );
  return {
    host,
    bodyEl: body,
    measure,
    gutter,
    bodyCentre: bodyBox.left + body.clientLeft + body.clientWidth / 2,
    body: bodyBox,
    turn: turn.getBoundingClientRect(),
    margin: margin.getBoundingClientRect(),
    margins: Array.from(
      host.querySelectorAll<HTMLElement>(".sys-script-margin"),
    ),
    text: text.getBoundingClientRect(),
    avatar: avatar?.getBoundingClientRect(),
    name: host.querySelector(".sys-script-name")?.getBoundingClientRect(),
    note: host
      .querySelector(".sys-script-track-muted")
      ?.getBoundingClientRect(),
    time: host.querySelector(".sys-script-time")?.getBoundingClientRect(),
  };
}

function expectStacked(box: Awaited<ReturnType<typeof render>>) {
  expect(box.margin.bottom).toBeLessThanOrEqual(box.text.top + 0.5);
  expect(Math.abs(box.margin.left - box.text.left)).toBeLessThan(0.5);
  expect(box.text.width).toBeGreaterThan(box.turn.width - 1);
}

for (const theme of ["light", "dark"] as const) {
  describe(`script measure, ${theme}`, () => {
    const setup = async (width = 1440, height = 900) => {
      await page.viewport(width, height);
      document.documentElement.setAttribute("data-theme", theme);
    };

    it("stacks the speaker above the text at the default pane", async () => {
      await setup();
      const box = await render(375);
      expectStacked(box);
      expect(box.text.width).toBeGreaterThanOrEqual(340);
      expect(box.avatar?.width).toBe(20);
    });

    it("shows the turn time without a hover", async () => {
      await setup();
      const box = await render(375);
      const time = box.host.querySelector(".sys-script-time");
      expect(matchMedia("(pointer: fine)").matches).toBe(true);
      expect(time && getComputedStyle(time).opacity).toBe("1");
    });

    it("switches layout at 28.5rem of Script width", async () => {
      await setup();
      expectStacked(await render(455));
      root?.unmount();
      host?.remove();
      const beside = await render(457);
      expect(beside.margin.right).toBeLessThanOrEqual(beside.text.left + 0.5);
      expect(Math.abs(beside.margin.top - beside.text.top)).toBeLessThan(2);
    });

    it("keeps the muted note on the name's row when narrow", async () => {
      await setup();
      const box = await render(375, { muted: true });
      expect(box.note).toBeDefined();
      expect(
        Math.abs((box.note?.top ?? 0) - (box.name?.top ?? 0)),
      ).toBeLessThan(8);
      expect(box.note?.height).toBeLessThan(20);
      expect(box.note?.left).toBeGreaterThanOrEqual(
        (box.name?.right ?? 0) - 0.5,
      );
      expect(box.note?.right).toBeLessThanOrEqual(box.margin.right + 0.5);
    });

    it("wraps muted margin controls inside a 360px pane at 200% text", async () => {
      await setup();
      const box = await render(360, {
        muted: true,
        rootPx: 32,
        speakerName: "Alexandria-Montgomery-Longname",
      });
      expect(box.note).toBeDefined();
      expect(box.note?.top).toBeGreaterThanOrEqual(
        (box.name?.bottom ?? 0) - 0.5,
      );
      expect(box.note?.left).toBeGreaterThanOrEqual(box.margin.left - 0.5);
      expect(box.note?.right).toBeLessThanOrEqual(box.margin.right + 0.5);
      expect(box.time?.left).toBeGreaterThanOrEqual(box.margin.left - 0.5);
      expect(box.time?.right).toBeLessThanOrEqual(box.margin.right + 0.5);
      expect(box.bodyEl.scrollWidth).toBeLessThanOrEqual(
        box.bodyEl.clientWidth,
      );
    });

    it("gives a continued turn no margin row when narrow", async () => {
      await setup();
      const box = await render(375);
      const empty = box.margins.filter((margin) => !margin.firstChild);
      expect(empty.length).toBeGreaterThan(0);
      for (const margin of empty) {
        expect(margin.getBoundingClientRect().height).toBe(0);
      }
    });

    it("decides by rem so large text stacks the default pane only", async () => {
      await setup();
      const narrow = await render(752, { rootPx: 32 });
      expectStacked(narrow);
      expect(narrow.bodyEl.scrollWidth).toBeLessThanOrEqual(
        narrow.bodyEl.clientWidth,
      );
      root?.unmount();
      host?.remove();
      const wide = await render(1232, { rootPx: 32 });
      expect(wide.margin.right).toBeLessThanOrEqual(wide.text.left + 0.5);
      expect(Math.abs(wide.margin.width - 176)).toBeLessThanOrEqual(1);
      expect(wide.bodyEl.scrollWidth).toBeLessThanOrEqual(
        wide.bodyEl.clientWidth,
      );
    });

    it("centres the 68-character text column in a wide Script", async () => {
      await setup(1920, 1080);
      const box = await render(1280);
      expect(Math.abs(box.text.width - box.measure)).toBeLessThan(1);
      expect(
        Math.abs((box.text.left + box.text.right) / 2 - box.bodyCentre),
      ).toBeLessThan(1);
      expect(box.margin.right).toBeLessThanOrEqual(box.text.left + 0.5);
    });

    it("pins the turn at its cap with today's start padding between narrow and centred", async () => {
      await setup();
      // 68ch is a font metric, so pick the width from it: measure + 200px
      // leaves the start padding at its 24px floor and the end padding at
      // gutter, which is exactly where the turn reaches its cap.
      const probe = await render(860);
      const measure = probe.measure;
      root?.unmount();
      host?.remove();
      const box = await render(Math.round(measure + 200));
      expect(
        Math.abs(box.turn.width - (box.gutter + box.measure)),
      ).toBeLessThan(1);
      expect(Math.abs(box.turn.left - box.body.left - 24)).toBeLessThan(0.5);
      expect(Math.abs(box.margin.width - box.gutter)).toBeLessThan(1);
    });

    it("keeps today's padding and column in a 40rem pane", async () => {
      await setup();
      const box = await render(615);
      expect(
        Math.abs(box.text.left - box.margin.left - box.gutter),
      ).toBeLessThan(1);
      expect(box.margin.right).toBeLessThanOrEqual(box.text.left + 0.5);
      expect(Math.abs(box.turn.left - box.body.left - 24)).toBeLessThan(0.5);
    });

    it("keeps the speaker's name and place before the words at both widths", async () => {
      await setup();
      const names: (string | null)[] = [];
      for (const width of [375, 615]) {
        const box = await render(width);
        const button = box.host.querySelector<HTMLElement>(
          ".sys-script-speaker",
        );
        const text = box.host.querySelector<HTMLElement>(".sys-script-text");
        expect(button).not.toBeNull();
        expect(
          (button?.compareDocumentPosition(text as Node) ?? 0) &
            Node.DOCUMENT_POSITION_FOLLOWING,
        ).toBeTruthy();
        names.push(button?.getAttribute("aria-label") ?? null);
        root?.unmount();
        host?.remove();
      }
      expect(names[0]).toBeTruthy();
      expect(names[0]).toBe(names[1]);
    });
  });
}
