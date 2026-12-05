import { expect, type Locator, test } from "@playwright/test";
import { expectSurfaceAxeClean } from "./axe";
import { CHROMIUM_FAKE_MEDIA_ARGS } from "./launchOptions";
import { hostRecordSnapshot, openHostMore } from "./recordRoom";
import { inRoom, LAPTOP, phoneAt } from "./recordRoomPages";

test.use({ launchOptions: { args: [...CHROMIUM_FAKE_MEDIA_ARGS] } });
const WAIT = "Wait for the current action to finish.";
const SETTINGS = [
  {
    label: "Quiet please countdown",
    command: "SetPreRoll",
    payload: { enabled: false },
  },
  { label: "Record my mic", command: "Consent", payload: { accepted: false } },
] as const;

async function description(button: Locator): Promise<Locator> {
  const id = await button.getAttribute("aria-describedby");
  expect(id).toBeTruthy();
  return button.page().locator(`[id="${id}"]`);
}

async function expectUncovered(locator: Locator): Promise<void> {
  await expect(locator).toBeInViewport({ ratio: 1 });
  expect(
    await locator.evaluate((element) => {
      const rect = element.getBoundingClientRect();
      return element.contains(
        document.elementFromPoint(
          rect.x + rect.width / 2,
          rect.y + rect.height / 2,
        ),
      );
    }),
  ).toBe(true);
}

for (const { name, options, large } of [
  { name: "desktop", options: LAPTOP, large: false },
  { name: "phone", options: phoneAt(390), large: false },
  { name: "short phone 200%", options: phoneAt(320, 568), large: true },
]) {
  for (const setting of SETTINGS) {
    test(`${name}: explains waiting for ${setting.label}`, async ({
      browser,
    }, info) => {
      await inRoom(
        browser,
        { host: options },
        async ({ host, projectPath }) => {
          if (large)
            await host.locator("html").evaluate((node) => {
              node.style.fontSize = "32px";
            });
          const more = await openHostMore(host);
          const countdown = more.getByRole("button", {
            name: "Quiet please countdown",
          });
          const mic = more.getByRole("button", { name: "Record my mic" });
          const active = more.getByRole("button", { name: setting.label });
          const note = (await description(active)).locator(
            "span:not([aria-hidden])",
          );
          const live = more.getByRole("status").filter({ hasText: WAIT });
          await expect(active).toHaveAttribute("aria-pressed", "true");
          await expect(active).toBeEnabled();
          await expect(live).toHaveCount(0);
          let release!: () => void;
          const held = new Promise<void>((resolve) => {
            release = resolve;
          });
          const commands: unknown[] = [];
          await host.route("**/api/record/command", async (route) => {
            const body = route.request().postDataJSON();
            if (body?.command_type === setting.command) {
              commands.push(body.payload);
              await held;
            }
            await route.continue();
          });
          try {
            await active.scrollIntoViewIfNeeded();
            const before = await active.boundingBox();
            expect(before).not.toBeNull();
            if (options.hasTouch) await active.tap();
            else await active.press("Enter");
            await expect.poll(() => commands.length).toBe(1);
            for (const button of [countdown, mic]) {
              await expect(button).toBeDisabled();
              await expect(button).toHaveAccessibleDescription(WAIT);
              await expect(
                (await description(button)).locator("span:not([aria-hidden])"),
              ).toHaveText(WAIT);
            }
            await expect(live).toHaveCount(1);
            await expect(active).toBeFocused();
            await expectUncovered(active);
            await expectUncovered(note);
            const waiting = await active.boundingBox();
            expect(waiting).toEqual(before);
            await info.attach("wait geometry", {
              body: JSON.stringify({
                viewport: host.viewportSize(),
                setting: setting.label,
                before,
                waiting,
                reason: await note.boundingBox(),
              }),
              contentType: "application/json",
            });
            await expect(more.locator(".sys-sheet-centered")).toHaveCount(1);
            await expectSurfaceAxeClean(host, ".sys-sheet-centered");
            await host.screenshot({ path: info.outputPath("waiting.png") });
            await active.press("Enter");
          } finally {
            release();
          }
          await expect(countdown).toBeEnabled();
          await expect(mic).toBeEnabled();
          await expect(active).toHaveAttribute("aria-pressed", "false");
          await expect(live).toHaveCount(0);
          await expect(countdown).toHaveAccessibleDescription(
            /Counts down 3 seconds/,
          );
          await expect(mic).toHaveAccessibleDescription(
            setting.command === "Consent"
              ? /Off: you run the session/
              : /On: your mic is recorded/,
          );
          const snapshot = await hostRecordSnapshot(host, projectPath);
          if (setting.command === "SetPreRoll") {
            expect(snapshot).toMatchObject({ pre_roll_enabled: false });
          } else {
            expect(
              snapshot.participants.find(
                (participant) => participant.participant_id === "p_host",
              ),
            ).toMatchObject({ consented: false });
          }
          expect(commands).toEqual([setting.payload]);
        },
      );
    });
  }
}
