import { afterEach, expect, it } from "vitest";
import { page } from "vitest/browser";
import { mount, one, unmount } from "../test/timelineBrowser";
import { RoomView } from "./RoomView";
import type { RoomPerson } from "./roomViewModel";

afterEach(unmount);

const person = (name: string, colorIndex: number): RoomPerson => ({
  role: "guest",
  person: { name, colorIndex },
  presence: "live",
  connection: "good",
});

const people: RoomPerson[] = [
  { ...person("Maya Okafor", 0), role: "host", you: true },
  person("Jon", 3),
  person("Anneke de Vries", 1),
  person("Joss", 2),
];

it("keeps the host's live dock, status pill and every tile reachable at 360 px and 32 px text", async () => {
  document.documentElement.style.fontSize = "32px";
  await mount(
    <div style={{ blockSize: 640 }}>
      <RoomView
        seat="host"
        title="Episode 14: the one about the mic"
        phase={{ kind: "live", take: 1, clockSec: 724 }}
        people={people}
        notes={[]}
        selfId="p_host"
        lookingIn={0}
        onSendNote={() => {}}
        onStartTake={() => {}}
        onStopTake={() => {}}
        onPause={() => {}}
        onMore={() => {}}
        onMute={() => {}}
        onComment={() => {}}
        viewerWidth="phone"
      />
    </div>,
    360,
  );
  const reachable = (el: Element, name: string) => {
    el.scrollIntoView({ block: "nearest" });
    const box = el.getBoundingClientRect();
    expect(box.left, name).toBeGreaterThanOrEqual(0);
    expect(box.right, name).toBeLessThanOrEqual(360.5);
    const hit = document.elementFromPoint(
      box.left + box.width / 2,
      Math.max(0, box.top) + Math.min(box.height, 40) / 2,
    );
    expect(el.contains(hit), name).toBe(true);
  };
  for (const name of ["Mute", "Comment", "Stop take", "Pause take", "More"]) {
    reachable(page.getByRole("button", { name, exact: true }).element(), name);
  }
  reachable(one(".sys-room-view-header .sys-pill"), "status pill");
  const tiles = document.querySelectorAll(".sys-room-view-grid > *");
  expect(tiles.length).toBe(people.length);
  for (const tile of tiles) reachable(tile, "tile");
});
