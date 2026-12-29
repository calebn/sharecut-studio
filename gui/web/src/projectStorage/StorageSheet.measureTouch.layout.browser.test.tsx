import { cleanup, render } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { page } from "vitest/browser";
import { storagePanel } from "../test/storageFixtures";
import { StorageSheet } from "./StorageSheet";

afterEach(cleanup);

const noop = () => {};

for (const [name, overrides] of [
  ["free to change", {}],
  [
    "held by originals to get back",
    { files: { cloud_only: { count: 5, bytes: 3e9 } } },
  ],
  ["on a browser that can't connect a bucket", { can_manage_keys: false }],
] as const) {
  it(`holds 44 px for each storage choice: ${name}`, async () => {
    await page.viewport(390, 844);
    expect(matchMedia("(pointer: coarse)").matches).toBe(true);
    render(
      <StorageSheet
        open
        phone
        panel={storagePanel(overrides)}
        failed={false}
        run={null}
        outcome={null}
        spaceOutcome={null}
        busy={null}
        error={null}
        checked={null}
        note={null}
        onClose={noop}
        onRetry={noop}
        onFree={noop}
        onMode={noop}
        onCopy={noop}
        onStop={noop}
        onFetch={noop}
        onSave={async () => null}
        onRemove={noop}
        onCheck={noop}
      />,
    );
    await document.fonts.ready;
    const choices = [
      ...document.querySelectorAll('input[name="storage-mode"]'),
    ].map((input) => input.closest("label"));
    expect(choices).toHaveLength(2);
    for (const target of [
      ...choices,
      ...document.querySelectorAll(".storage-sheet-select > select"),
    ]) {
      const box = target?.getBoundingClientRect();
      expect(box?.height).toBeGreaterThanOrEqual(43.5);
      expect(box?.width).toBeGreaterThanOrEqual(43.5);
    }
  });
}
