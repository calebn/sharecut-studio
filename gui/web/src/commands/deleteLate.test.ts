import { beforeEach, expect, it, vi } from "vitest";

const gates = vi.hoisted(() => ({ done: [] as Array<() => void> }));
vi.mock("../api", async (original) => {
  const wait = () =>
    new Promise((resolve) => gates.done.push(() => resolve("head-2")));
  return {
    ...(await original<object>()),
    deleteClips: vi.fn(wait),
    deleteChapter: vi.fn(wait),
    deleteComment: vi.fn(wait),
    deleteSocialClip: vi.fn(wait),
  };
});
vi.mock("../shareMode", async (original) => ({
  ...(await original<object>()),
  canManageProjects: () => true,
}));

import { useDawStore } from "../state/dawStore";
import { first } from "../test/at";
import { minimalProject } from "../test/fixtures";
import { runDeleteClips } from "./editing";
import { clearRegisteredCommands, execute } from "./execute";
import { registerDawCommands } from "./register";
import { removeComment, removeSocial } from "./removeSelected";

const clip = (id: string, start: number) => ({
  id,
  track_id: "host",
  source_start: start,
  source_end: start + 2,
  timeline_start: start,
  timeline_end: start + 2,
  fade_in_ms: 0,
  fade_out_ms: 0,
  join_in_mode: "fade",
  source_id: null,
  source_duration_sec: null,
  recording_key: null,
});

beforeEach(() => {
  gates.done = [];
  clearRegisteredCommands();
  registerDawCommands();
  useDawStore.getState().hydrate(
    "/a/episode.sharecut",
    minimalProject({
      clips: { tracks: { host: [clip("c1", 0), clip("c2", 4)] } },
    } as never),
  );
});

it("deleting a clip keeps the clip selected meanwhile", async () => {
  const running = runDeleteClips(["c1"], false);
  await vi.waitFor(() => expect(gates.done).toHaveLength(1));
  const next = { kind: "clip", id: "c2", trackId: "host" };
  useDawStore.getState().setSelection(next as never, null);
  expect(useDawStore.getState().selection).toMatchObject({ id: "c2" });
  first(gates.done)();
  expect(await running).toEqual({ status: "ok" });
  expect(useDawStore.getState().selection).toMatchObject({ id: "c2" });
});

it("removing a chapter keeps the clip selected meanwhile", async () => {
  useDawStore
    .getState()
    .setSelection({ kind: "chapter", id: "ch1", time: 3 } as never, null);
  const running = execute("edit.delete");
  await vi.waitFor(() => expect(gates.done).toHaveLength(1));
  useDawStore
    .getState()
    .setSelection({ kind: "clip", id: "c2", trackId: "host" } as never, null);
  expect(useDawStore.getState().selection).toMatchObject({ id: "c2" });
  first(gates.done)();
  await running;
  expect(useDawStore.getState().selection).toMatchObject({ id: "c2" });
});

for (const [name, kind, remove] of [
  ["comment", "comment", removeComment],
  ["social clip", "social", removeSocial],
] as const) {
  it(`a late ${name} removal keeps what was selected meanwhile`, async () => {
    const store = useDawStore.getState();
    store.setSelection({ kind, id: "a" } as never, null);
    const running = remove("a");
    store.setSelection({ kind, id: "b" } as never, null);
    first(gates.done)();
    await running;
    expect(useDawStore.getState().selection).toMatchObject({ kind, id: "b" });
  });
}

it("a late removal says nothing in the episode opened meanwhile", async () => {
  const said = vi.fn();
  const running = removeComment("a");
  useDawStore.setState({
    projectPath: "/b/episode.sharecut",
    announceStatus: said,
  } as never);
  first(gates.done)();
  await running;
  expect(said).not.toHaveBeenCalled();
});

const sel = (v: unknown) =>
  useDawStore.getState().setSelection(v as never, null);
it("shift-added clip stays (reply before the refresh)", async () => {
  sel({ kind: "clip", id: "c1", trackId: "host" });
  const r = runDeleteClips(["c1"], false);
  await vi.waitFor(() => expect(gates.done).toHaveLength(1));
  sel({ kind: "clip", id: "c2", trackId: "host", ids: ["c1", "c2"] });
  first(gates.done)();
  await r;
  expect(useDawStore.getState().selection).toMatchObject({ id: "c2" });
});
it("multi delete, refresh first then reply: nothing deleted stays selected", async () => {
  sel({ kind: "clip", id: "c1", trackId: "host", ids: ["c1", "c2"] });
  const r = runDeleteClips(["c1", "c2"], false);
  await vi.waitFor(() => expect(gates.done).toHaveLength(1));
  useDawStore
    .getState()
    .hydrate(
      "/a/e.sharecut",
      minimalProject({ clips: { tracks: { host: [clip("c3", 8)] } } } as never),
    );
  first(gates.done)();
  await r;
  expect(useDawStore.getState().selection).toBeNull();
});
it("the same comment clicked again while it is removed is not left selected", async () => {
  sel({ kind: "comment", id: "a" });
  const r = removeComment("a");
  sel({ kind: "comment", id: "a" });
  first(gates.done)();
  await r;
  expect(useDawStore.getState().selection).toBeNull();
});
