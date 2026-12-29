import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { page } from "vitest/browser";
import { StatusRow } from "./StatusRow";

afterEach(cleanup);

it("gives an expandable row's toggle 44 px under a finger", async () => {
  await page.viewport(390, 844);
  expect(matchMedia("(pointer: coarse)").matches).toBe(true);
  render(
    <StatusRow state="running" title="Uploading takes" onToggle={() => {}}>
      <StatusRow state="running" title="Take 1" />
    </StatusRow>,
  );
  await document.fonts.ready;
  const toggle = screen.getByRole("button", { name: /Uploading takes/ });
  expect(toggle.getBoundingClientRect().height).toBeGreaterThanOrEqual(43.5);
});
