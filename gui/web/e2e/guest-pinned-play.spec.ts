import fs from "node:fs";
import path from "node:path";
import { expect, test } from "@playwright/test";
import { press, SIZES, withSharedProject } from "./guestLink";
import { expectPausedClockToHold, playButton } from "./playback";
import { silenceWav } from "./shareableProject";
import { createReviewShare, openGuestShare } from "./shareNavigation";
import { parseTimecodeSec } from "./timecode";

const EPISODE_DELAY_MS = 1_500;

for (const size of SIZES) {
  for (const role of ["viewer", "commenter"] as const) {
    test(`Play works on a pinned ${role} link on ${size.name}`, async ({
      browser,
    }) => {
      await withSharedProject(
        browser,
        [
          {
            viewport: { width: size.width, height: size.height },
            hasTouch: size.touch,
          },
        ],
        [],
        async ([host, guest], _links, projectPath) => {
          fs.writeFileSync(
            path.join(path.dirname(projectPath), "artifacts", "premix.wav"),
            silenceWav(60),
          );
          const token = await createReviewShare(host!, projectPath, role, {
            frozen: true,
          });
          await guest!.addInitScript(() => {
            const made: HTMLAudioElement[] = [];
            Object.assign(window, { __audio: made });
            window.Audio = new Proxy(window.Audio, {
              construct(target, args) {
                const el = Reflect.construct(target, args) as HTMLAudioElement;
                made.push(el);
                return el;
              },
            });
          });
          await guest!.route(
            `**/api/review/${token}/daw/document/state*`,
            async (route) => {
              await new Promise((resolve) =>
                setTimeout(resolve, EPISODE_DELAY_MS),
              );
              await route.continue();
            },
          );
          await openGuestShare(guest!, token);
          const hint = guest!.getByRole("button", { name: "Dismiss hint" });
          await press(hint, size.touch);

          const players = () =>
            guest!.evaluate(() =>
              (window as unknown as { __audio: HTMLAudioElement[] }).__audio
                .filter((el) => el.src.includes("/daw/audio"))
                .map((el) => ({ paused: el.paused, at: el.currentTime })),
            );
          const clock = guest!.locator(".sys-player-now");
          const seconds = async () => parseTimecodeSec(await clock.innerText());

          await press(playButton(guest!), size.touch);
          await expect.poll(seconds).toBeGreaterThan(1);
          expect(await players()).toEqual([
            expect.objectContaining({ paused: false }),
          ]);

          const pause = guest!.getByRole("button", {
            name: "Pause",
            exact: true,
          });
          await press(pause, size.touch);
          await expectPausedClockToHold(clock);

          await press(
            guest!.getByRole("button", { name: "Forward 15 seconds" }),
            size.touch,
          );
          await expect.poll(seconds).toBeGreaterThan(15);
          await press(playButton(guest!), size.touch);
          await expect.poll(seconds).toBeGreaterThan(17);
          const [only, ...others] = await players();
          expect(others).toEqual([]);
          expect(only!.paused).toBe(false);
          expect(only!.at).toBeGreaterThan(17);
        },
      );
    });
  }
}
