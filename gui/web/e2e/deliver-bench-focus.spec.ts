import { expect, test } from "@playwright/test";
import { setRootFontSize } from "./rootFontSize";
import { withShareableProject } from "./shareableProject";
import { openDeliverOutput, openProject } from "./stageNav";

test("Deliver bench keeps visible focus on height shrink and names output rows", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  await withShareableProject(async (projectPath) => {
    await openProject(page, projectPath, { stage: "deliver" });
    await setRootFontSize(page, 20);
    await openDeliverOutput(page, "Episode file");
    const row = page.getByRole("button", {
      name: "Episode file, Never exported",
      exact: true,
    });
    await expect(row).toBeVisible();
    await expect(row).not.toHaveAttribute("aria-label");
    await expect(row.locator(".sys-status-title")).toHaveText("Episode file");
    await expect(row.locator(".sys-status-detail")).toHaveText(
      "Never exported",
    );
    const bench = page.locator(".dv-bench");
    const control = bench.getByRole("button", {
      name: "Editable DAW session Experimental",
    });
    await control.focus();
    await expect(control).toBeFocused();
    const visible = () =>
      control.evaluate((element) => {
        const host = element.closest(".dv-bench")!;
        const target = element.getBoundingClientRect();
        const box = host.getBoundingClientRect();
        return target.top >= box.top && target.bottom <= box.bottom;
      });
    expect(await visible()).toBe(true);
    await page.setViewportSize({ width: 1280, height: 500 });
    await expect.poll(visible).toBe(true);
    await expect(control).toBeFocused();
    expect(await bench.evaluate((el) => el.scrollTop)).toBeGreaterThan(0);
  });
});
