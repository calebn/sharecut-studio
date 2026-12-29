import { afterEach, expect, it } from "vitest";
import { page, userEvent } from "vitest/browser";
import {
  mountInBrowser,
  must,
  unmountFromBrowser,
} from "../../test/mountInBrowser";
import { FixTextField } from "./FixTextField";

afterEach(unmountFromBrowser);

it("shows every word whole at both ends, and stays wide enough to hit when short", async () => {
  await page.viewport(1280, 800);
  const host = await mountInBrowser(
    <FixTextField value="smaller" label="Fix text" onDone={() => {}} />,
    "inline-size:640px;margin:var(--space-8);",
  );
  const field = must<HTMLInputElement>(host, "input");
  for (const word of ["WWWW", "mmmmmmmm", "Washington"]) {
    await userEvent.fill(field, word);
    for (const key of ["{End}", "{Home}"]) {
      await userEvent.keyboard(key);
      expect(field.scrollLeft, `${word} ${key}`).toBe(0);
      expect(field.scrollWidth, `${word} ${key}`).toBeLessThanOrEqual(
        field.clientWidth,
      );
    }
  }
  await userEvent.fill(field, "a");
  expect(field.getBoundingClientRect().width).toBeGreaterThanOrEqual(48);
});
