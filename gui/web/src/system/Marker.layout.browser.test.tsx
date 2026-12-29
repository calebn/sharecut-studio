import { afterEach, expect, it } from "vitest";
import { page } from "vitest/browser";
import {
  mountInBrowser,
  must,
  unmountFromBrowser,
} from "../test/mountInBrowser";
import { Marker } from "./Marker";

afterEach(unmountFromBrowser);

it("leaves the lane under a chapter's span to the comment range beneath it", async () => {
  await page.viewport(1280, 800);
  const host = await mountInBrowser(
    <div style={{ position: "relative", blockSize: "1.5rem" }}>
      <Marker
        kind="comment"
        author="Maya"
        time="4:10"
        at={0.2}
        to={0.5}
        onSelect={() => {}}
      />
      <Marker
        kind="chapter"
        title="Intro"
        time="8:00"
        at={0.24}
        to={0.4}
        onSelect={() => {}}
      />
    </div>,
    "inline-size:1000px;margin:var(--space-8);",
  );
  const range = must(host, 'button[aria-label^="Comment by Maya"]');
  const chapter = must(host, 'button[aria-label^="Chapter Intro"]');
  const box = range.getBoundingClientRect();
  const x = box.x + box.width * 0.65;
  expect(x).toBeGreaterThan(chapter.getBoundingClientRect().right);
  expect(
    document.elementFromPoint(x, box.y + box.height / 2)?.closest("button"),
  ).toBe(range);
});
