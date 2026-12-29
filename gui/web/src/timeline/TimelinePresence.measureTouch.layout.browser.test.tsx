import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { cdp, page, userEvent } from "vitest/browser";
import { useDawStore } from "../state/dawStore";
import { minimalProject, sampleTrack, sessionRoster } from "../test/fixtures";
import { TimelinePresence } from "./TimelinePresence";

afterEach(() => {
  cleanup();
  useDawStore.setState({
    localClientId: null,
    sessionClients: sessionRoster([]),
  });
});

const remote = (id: string, playhead: number) => ({
  client_id: id,
  role: "viewer",
  playhead_sec: playhead,
  last_seen_ns: Date.now() * 1e6,
  meta: { display_name: id },
});

async function showCrowd() {
  await page.viewport(390, 844);
  useDawStore
    .getState()
    .hydrate(
      "/tmp/p.json",
      minimalProject({ tracks: [sampleTrack({ id: "host" })] }),
    );
  useDawStore.setState({
    localClientId: "me",
    sessionRosterVersion: 5,
    sessionClients: sessionRoster([
      { client_id: "me", role: "viewer", playhead_sec: 1 },
      remote("bea", 12),
      remote("cy", 12.1),
      remote("di", 12.2),
    ]),
  });
  render(
    <div style={{ position: "relative", inlineSize: 360, blockSize: 200 }}>
      <TimelinePresence
        canvasWidthPx={360}
        viewportPx={360}
        zoomPxPerSec={10}
        laneHeight={80}
        markerLaneHeightPx={48}
        followingClientId={null}
      />
    </div>,
  );
  await document.fonts.ready;
  const pill = () =>
    document.querySelector<HTMLButtonElement>("button.sys-presence-hit");
  await expect.poll(pill).not.toBeNull();
  return pill()!;
}

it("opens a +N menu whose rows a finger can reach, and closes it from anywhere in the pill's press area", async () => {
  const pill = await showCrowd();
  const press = pill.getBoundingClientRect();
  await userEvent.click(pill);
  const menu = await screen.findByRole("menu");
  const rows = screen.getAllByRole("menuitem");
  expect(rows).toHaveLength(3);
  for (const row of rows) {
    const box = row.getBoundingClientRect();
    expect(box.height).toBeGreaterThanOrEqual(43.5);
    expect(box.left).toBeGreaterThanOrEqual(0);
    expect(box.right).toBeLessThanOrEqual(390);
    const hit = document.elementFromPoint(
      box.x + box.width / 2,
      box.y + box.height / 2,
    );
    expect(row.contains(hit)).toBe(true);
  }
  // The unseen trigger reaches the whole press area, so a press beside the pill is its own.
  const beside = document.elementFromPoint(press.x + 2, press.y + 2);
  expect(beside?.classList.contains("timeline-presence-anchor")).toBe(true);
  await userEvent.click(beside as Element, {
    position: { x: 1, y: 1 },
    force: true,
  });
  await expect.poll(() => menu.isConnected).toBe(false);
});

it("keeps the flag and the menu's dot visible under forced colors", async () => {
  const pill = await showCrowd();
  await userEvent.click(pill);
  await screen.findByRole("menu");
  await cdp().send("Emulation.setEmulatedMedia", {
    features: [{ name: "forced-colors", value: "active" }],
  });
  try {
    for (const selector of [".sys-presence-flag", ".timeline-presence-dot"]) {
      const style = getComputedStyle(document.querySelector(selector)!);
      expect(style.borderTopStyle).toBe("solid");
      expect(Number.parseFloat(style.borderTopWidth)).toBeGreaterThan(0);
    }
  } finally {
    await cdp().send("Emulation.setEmulatedMedia", {
      features: [{ name: "forced-colors", value: "none" }],
    });
  }
});
