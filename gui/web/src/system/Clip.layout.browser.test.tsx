import { afterEach, expect, it } from "vitest";
import { cdp, page } from "vitest/browser";
import {
  mountInBrowser,
  must,
  unmountFromBrowser,
} from "../test/mountInBrowser";
import { Clip } from "./Clip";

afterEach(async () => {
  unmountFromBrowser();
  await cdp().send("Emulation.setEmulatedMedia", { features: [] });
});

/** Two butted bars as the overlay lane draws them, the second selected. */
const lane = async () => {
  await page.viewport(1280, 800);
  return mountInBrowser(
    <div style={{ position: "relative", blockSize: 28 }}>
      {(["a", "b"] as const).map((id, at) => (
        <div
          key={id}
          style={{ position: "absolute", insetBlock: 0, left: at * 200 }}
        >
          <Clip
            id={id}
            name={`Still: ${id}`}
            colorIndex={3}
            start={at * 5}
            duration={5}
            pxPerSecond={40}
            room={{ before: 1, after: 1 }}
            slim
            selected={id === "b"}
            onSelect={() => {}}
          />
        </div>
      ))}
    </div>,
    "margin:var(--space-8);",
  );
};

const at = (x: number, y: number) => {
  const hit = document.elementFromPoint(x, y);
  const id = hit?.closest(".sys-clip")?.getAttribute("data-clip-id") ?? "none";
  const handle = hit?.closest("[data-handle]")?.getAttribute("data-handle");
  return `${id}:${handle ?? "body"}`;
};

it("shows a selected bar's trim tabs on its own edges, and nothing of it reaches onto its neighbour", async () => {
  const host = await lane();
  const clip = must(host, '[data-clip-id="b"]').getBoundingClientRect();
  const middle = clip.y + clip.height / 2;
  expect(at(clip.x + 3, middle)).toBe("b:trim-in");
  expect(at(clip.right - 3, middle)).toBe("b:trim-out");
  for (const inset of [1, 3, 5]) {
    expect(at(clip.x - inset, middle)).toBe("a:body");
  }
  const tab = (id: string) =>
    getComputedStyle(
      must(
        host,
        `[data-clip-id="${id}"] [data-handle=trim-out] .sys-clip-grip`,
      ),
    ).opacity;
  expect([tab("a"), tab("b")]).toEqual(["0", "1"]);
});

it("draws its border, selection and trim tabs under forced colors", async () => {
  const host = await lane();
  await cdp().send("Emulation.setEmulatedMedia", {
    features: [{ name: "forced-colors", value: "active" }],
  });
  const selected = must(host, '[data-clip-id="b"]');
  expect(getComputedStyle(selected).borderTopWidth).toBe("1px");
  expect(getComputedStyle(selected).outlineStyle).toBe("solid");
  expect(
    getComputedStyle(must(selected, ".sys-clip-grip")).borderTopWidth,
  ).toBe("1px");
});
