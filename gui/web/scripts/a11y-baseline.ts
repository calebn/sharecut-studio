/**
 * What assistive tech is told by every story, as `story | role | name | description` lines from Chromium's full
 * accessibility tree. Run it on two builds and diff the files: a change that should alter no name or description
 * must give an empty diff. The output is evidence, not a committed fixture.
 *
 *   npm run build-storybook && npx vite-node scripts/a11y-baseline.ts /tmp/names.txt [story-id-substring]
 *
 * With `--tips` the lines are `story | tag | name | drawn tip` instead: what a pointer resting on an element shows,
 * which the accessibility tree cannot say.
 */
import { writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { type Browser, chromium, type Page } from "@playwright/test";
import { preview } from "vite";
import { storyUrl } from "../e2e-storybook/storyUrl.ts";

const PAGES = 3;
const TIPS = process.argv.includes("--tips");
/** Layout boxes and bare wrappers: they say nothing, and their text is in the name of what holds them. */
const SILENT = new Set(["InlineTextBox", "StaticText", "LineBreak", "none"]);

type AXValue = { value?: string };
type AXNode = {
  nodeId: string;
  parentId?: string;
  childIds?: string[];
  ignored: boolean;
  role?: AXValue;
  name?: AXValue;
  description?: AXValue;
};

function lines(nodes: AXNode[]): string[] {
  const byId = new Map(nodes.map((node) => [node.nodeId, node]));
  const out: string[] = [];
  const walk = (node: AXNode) => {
    const role = node.role?.value ?? "";
    // A drawn bubble is not what its control says, so it is left out.
    if (role === "tooltip") return;
    const name = node.name?.value ?? "";
    const description = node.description?.value ?? "";
    const says = name !== "" || description !== "";
    if (!node.ignored && !SILENT.has(role) && (says || role !== "generic")) {
      out.push(JSON.stringify([role, name, description]));
    }
    for (const id of node.childIds ?? []) {
      const child = byId.get(id);
      if (child) walk(child);
    }
  };
  for (const node of nodes) if (node.parentId === undefined) walk(node);
  return out;
}

/** Runs in the page: each element that draws a tip, with the role-ish facts that place it. */
function drawnTips(): string[] {
  const out: string[] = [];
  for (const element of document.querySelectorAll("body *")) {
    if (element.closest(".ui-tip")) continue;
    const svgTitle =
      element.tagName.toLowerCase() === "svg"
        ? element.querySelector(":scope > title")?.textContent
        : undefined;
    const tip =
      element.getAttribute("data-tip") ??
      element.getAttribute("title") ??
      svgTitle;
    if (!tip?.trim()) continue;
    const role = element.getAttribute("role") ?? "";
    const label = element.getAttribute("aria-label") ?? "";
    const text = (element.textContent ?? "").replace(/\s+/g, " ").trim();
    out.push(
      JSON.stringify([
        element.tagName.toLowerCase(),
        role,
        label || text.slice(0, 80),
        tip,
      ]),
    );
  }
  return out;
}

async function dump(page: Page, base: string, id: string): Promise<string[]> {
  await page.goto(`${base}${storyUrl(id, { theme: "light" })}`);
  await page.waitForFunction(() => {
    const phase = (
      window as unknown as {
        __STORYBOOK_PREVIEW__?: { currentRender?: { phase?: string } };
      }
    ).__STORYBOOK_PREVIEW__?.currentRender?.phase;
    return phase === "finished" || phase === "errored";
  });
  await page.evaluate(() => document.fonts.ready);
  const session = await page.context().newCDPSession(page);
  const read = async () => {
    if (TIPS) return page.evaluate(drawnTips);
    const tree = await session.send("Accessibility.getFullAXTree");
    return lines(tree.nodes as AXNode[]);
  };
  // Lazy panels and timers settle after the story reports itself finished.
  let last = await read();
  for (let turn = 0; turn < 20; turn += 1) {
    await page.waitForTimeout(250);
    const next = await read();
    const same = next.join("\n") === last.join("\n");
    last = next;
    if (same) break;
  }
  await session.detach();
  return last;
}

async function worker(
  browser: Browser,
  base: string,
  queue: string[],
  found: Map<string, string[]>,
) {
  for (let id = queue.shift(); id !== undefined; id = queue.shift()) {
    // A fresh context per story: no storage or focus carries over.
    const context = await browser.newContext({
      viewport: { width: 1280, height: 800 },
      reducedMotion: "reduce",
      colorScheme: "light",
    });
    const page = await context.newPage();
    await page.clock.setFixedTime(new Date("2026-01-01T12:00:00Z"));
    try {
      found.set(id, await dump(page, base, id));
    } catch (error) {
      found.set(id, [`FAILED ${String(error).split("\n")[0]}`]);
    }
    await context.close();
  }
}

const [out, only = ""] = process.argv.slice(2).filter((a) => a !== "--tips");
if (!out)
  throw new Error("usage: a11y-baseline.ts [--tips] <out-file> [id-substring]");

const root = fileURLToPath(new URL("..", import.meta.url));
const server = await preview({
  root,
  configFile: false,
  build: { outDir: "storybook-static" },
  preview: { host: "127.0.0.1", port: 6011, strictPort: false },
});
const base = (server.resolvedUrls?.local[0] ?? "").replace(/\/$/, "");
const index = (await (await fetch(`${base}/index.json`)).json()) as {
  entries: Record<string, { id: string; type: string }>;
};
const ids = Object.values(index.entries)
  .filter((entry) => entry.type === "story" && entry.id.includes(only))
  .map((entry) => entry.id)
  .sort();

const browser = await chromium.launch();
const queue = [...ids];
const found = new Map<string, string[]>();
await Promise.all(
  Array.from({ length: PAGES }, () => worker(browser, base, queue, found)),
);
await browser.close();
await server.close();

writeFileSync(
  out,
  ids
    .flatMap((id) => (found.get(id) ?? []).map((line) => `${id} ${line}\n`))
    .join(""),
);
console.log(`${ids.length} stories -> ${out}`);
