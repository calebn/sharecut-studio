import {
  expect,
  type Locator,
  type Page,
  type Request,
} from "@playwright/test";
import { openPanel } from "./stageNav";

/** The Script's words, and the ones that are selected. */
export const SCRIPT_WORD = ".sys-script-word";
export const SCRIPT_SELECTED = ".sys-script-word[data-selected]";

/** Open the Script and wait until words hydrate; returns the Script's body. */
export async function openScript(page: Page): Promise<Locator> {
  await openPanel(page, "transcript");
  const body = page.locator(".sys-script-body");
  await expect(body.locator(SCRIPT_WORD).first()).toBeVisible();
  return body;
}

export async function selectWord(page: Page, word: Locator): Promise<void> {
  const touch = await page.evaluate(() => navigator.maxTouchPoints > 0);
  if (!touch) {
    await word.dblclick();
    return;
  }
  await word.scrollIntoViewIfNeeded();
  const box = await word.boundingBox();
  if (!box) throw new Error("the word has no box to press");
  await longPressAt(
    page,
    { x: box.x + box.width / 2, y: box.y + box.height / 2 },
    word,
  );
}

const HOLD_PAST_LONG_PRESS_MS = 700;

export async function pressWordThatCannotSelect(
  page: Page,
  word: Locator,
): Promise<void> {
  const touch = await page.evaluate(() => navigator.maxTouchPoints > 0);
  if (!touch) {
    await word.dblclick();
    return;
  }
  await word.scrollIntoViewIfNeeded();
  const box = await word.boundingBox();
  if (!box) throw new Error("the word has no box to press");
  const cdp = await page.context().newCDPSession(page);
  try {
    const point = { x: box.x + box.width / 2, y: box.y + box.height / 2 };
    await cdp.send("Input.dispatchTouchEvent", {
      type: "touchStart",
      touchPoints: [{ ...point, id: 1 }],
    });
    const heldFrom = await page.evaluate(() => performance.now());
    await page.waitForFunction(
      ([from, hold]) => performance.now() - from >= hold,
      [heldFrom, HOLD_PAST_LONG_PRESS_MS],
    );
    await cdp.send("Input.dispatchTouchEvent", {
      type: "touchEnd",
      touchPoints: [],
    });
  } finally {
    await cdp.detach();
  }
}

export async function longPressAt(
  page: Page,
  point: { x: number; y: number },
  word: Locator,
): Promise<void> {
  const key = await word.first().getAttribute("data-word-key");
  const stable = key
    ? page.locator(`${SCRIPT_WORD}[data-word-key="${key}"]`).first()
    : word;
  if ((await stable.getAttribute("data-selected")) !== null) return;
  const cdp = await page.context().newCDPSession(page);
  try {
    await cdp.send("Input.dispatchTouchEvent", {
      type: "touchStart",
      touchPoints: [{ ...point, id: 1 }],
    });
    await expect(stable).toHaveAttribute("data-selected");
    await cdp.send("Input.dispatchTouchEvent", {
      type: "touchEnd",
      touchPoints: [],
    });
  } finally {
    await cdp.detach();
  }
}

/** True when Playwright aborted or disposed an in-flight route response during teardown. */
export function isRouteTeardownError(page: Page, error: unknown): boolean {
  if (page.isClosed()) return true;
  if (!(error instanceof Error)) return false;
  return /Response has been disposed|Target page, context or browser has been closed|Route is already handled/i.test(
    error.message,
  );
}

/**
 * Serve the project without pending edits. Specs share one live project and
 * earlier ones leave suggested cuts behind; the Script folds the words under a
 * suggestion into one hatched run, so they would no longer be words to count.
 * `transform` may also change the rest of the served project.
 */
export async function servePendingEditsCleared(
  page: Page,
  transform?: (project: Record<string, unknown>) => void,
): Promise<void> {
  await page.route(
    (url) => new URL(url).pathname === "/api/document/state",
    async (route) => {
      try {
        const response = await route.fetch();
        const body = (await response.json()) as Record<string, unknown>;
        const project = (body.project ?? body.patch) as Record<string, unknown>;
        project.pending_edits = [];
        transform?.(project);
        await route.fulfill({ response, json: body });
      } catch (error) {
        if (isRouteTeardownError(page, error)) {
          await route.abort().catch(() => undefined);
          return;
        }
        throw error;
      }
    },
  );
}

/**
 * Run `body` while collecting the `type` of every POSTed
 * `/api/document/command` on `page`, in order (`types` fills in live). The
 * request listener is detached when `body` settles, even if it throws.
 */
export async function withDocumentCommandTypes<T>(
  page: Page,
  body: (types: readonly string[]) => Promise<T>,
): Promise<T> {
  const types: string[] = [];
  const onRequest = (req: Request) => {
    if (req.method() !== "POST" || !req.url().includes("/api/document/command"))
      return;
    const type = (req.postDataJSON() as { type?: string } | null)?.type;
    if (type) types.push(type);
  };
  page.on("request", onRequest);
  try {
    return await body(types);
  } finally {
    page.off("request", onRequest);
  }
}
