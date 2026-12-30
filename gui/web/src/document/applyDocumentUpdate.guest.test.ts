import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it, vi } from "vitest";
import { loadDocumentState } from "../api/project";
import { shareProjectKey } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { minimalProject } from "../test/fixtures";
import { applyDocumentSnapshot } from "./applyDocumentUpdate";
import { resetDocumentAuthority } from "./authorityState";
import { resetDocumentSeqForTests } from "./cursor";
import type { DocumentSnapshot } from "./projectPatch";

vi.mock("../api/project", () => ({ loadDocumentState: vi.fn() }));

type Read = { shell: number; detail: number };
type Recorded = {
  boot: Record<string, Read>;
  steps: {
    name: string;
    frames: Record<string, { snapshot: DocumentSnapshot }[]>;
    reads?: Record<string, Read>;
  }[];
  bodies: DocumentSnapshot[];
};
const session = JSON.parse(
  readFileSync(
    resolve(
      process.cwd(),
      "../../tests/fixtures/document_delta/guest_sessions.json",
    ),
    "utf8",
  ),
) as Recorded;

const body = (index: number) => structuredClone(session.bodies[index]!);
const tick = () => new Promise((done) => setTimeout(done));
const shown = () => JSON.parse(JSON.stringify(useDawStore.getState().project));

function open(path: string, read: Read) {
  resetDocumentSeqForTests();
  resetDocumentAuthority(path);
  useDawStore.getState().hydrate(path, minimalProject());
  applyDocumentSnapshot(body(read.shell));
  applyDocumentSnapshot(body(read.detail));
}

function readDetailAsTheUnmountedHookWould(read: Read) {
  if (
    useDawStore.getState().project?.meta.hydration?.transcript_words === false
  )
    applyDocumentSnapshot(body(read.detail));
}

async function follow(link: string) {
  let now = session.boot[link]!;
  const loads: string[] = [];
  vi.mocked(loadDocumentState).mockReset();
  vi.mocked(loadDocumentState).mockImplementation(
    async (_path, phase) =>
      body(phase === "detail" ? now.detail : now.shell) as never,
  );
  const pages: { name: string; applied: unknown; read: Read }[] = [];
  open(shareProjectKey(link), now);
  for (const step of session.steps) {
    now = step.reads?.[link] ?? now;
    const before = vi.mocked(loadDocumentState).mock.calls.length;
    for (const frame of step.frames[link] ?? [])
      applyDocumentSnapshot(structuredClone(frame.snapshot));
    await tick();
    if (vi.mocked(loadDocumentState).mock.calls.length > before)
      loads.push(step.name);
    readDetailAsTheUnmountedHookWould(now);
    if (step.reads)
      pages.push({ name: step.name, applied: shown(), read: now });
  }
  return { loads, pages };
}

const NEW_WORD = "phrase fix";
const BASE_MOVED_BY_PAUSE = ["cut while paused", "cut after resume"];
const RELOADS = {
  viewer: [NEW_WORD, ...BASE_MOVED_BY_PAUSE],
  commenter: [NEW_WORD, ...BASE_MOVED_BY_PAUSE],
  editor: [NEW_WORD, ...BASE_MOVED_BY_PAUSE],
  paused: [NEW_WORD],
};
const OWN_PAUSE = ["pause", "resume"];

function fullReadFrom(read: Read): DocumentSnapshot {
  const shell = body(read.shell);
  const detail = body(read.detail);
  const project = shell.project!;
  const patch = detail.patch!;
  return {
    ...shell,
    project: {
      ...project,
      transcript: patch.transcript ?? project.transcript,
      meta: {
        ...project.meta,
        hydration: {
          ...project.meta.hydration,
          ...patch.meta?.hydration,
        },
      },
    },
  };
}

describe("a guest page applying what its socket is sent", () => {
  it.each(Object.keys(RELOADS) as (keyof typeof RELOADS)[])(
    "%s equals a reload after every step",
    async (link) => {
      const { loads, pages } = await follow(link);
      expect(loads.filter((name) => !OWN_PAUSE.includes(name))).toEqual(
        RELOADS[link],
      );
      for (const { name, applied, read } of pages) {
        open(shareProjectKey(`${link}-fresh`), read);
        expect(applied, name).toEqual(shown());
      }
    },
  );

  it.each(["viewer", "commenter", "editor"] as const)(
    "%s with transcript words recovers from phrase fix in one phase=full read and keeps applying deltas",
    async (link) => {
      let now = session.boot[link]!;
      const callsByStep: Record<string, string[]> = {};
      vi.mocked(loadDocumentState).mockReset();
      vi.mocked(loadDocumentState).mockImplementation(async (_path, phase) => {
        if (phase === "full") return fullReadFrom(now) as never;
        return body(phase === "detail" ? now.detail : now.shell) as never;
      });
      const path = shareProjectKey(link);
      resetDocumentSeqForTests();
      resetDocumentAuthority(path);
      useDawStore
        .getState()
        .hydrate(
          path,
          minimalProject(),
          link === "viewer"
            ? "view"
            : link === "commenter"
              ? "comment"
              : "edit",
          link === "viewer"
            ? ["play", "view"]
            : link === "commenter"
              ? ["play", "view", "comment", "suggest"]
              : ["play", "view", "comment", "suggest", "edit"],
          null,
          true,
        );
      applyDocumentSnapshot(body(now.shell));
      applyDocumentSnapshot(body(now.detail));
      const pages: { name: string; applied: unknown; read: Read }[] = [];
      for (const step of session.steps) {
        now = step.reads?.[link] ?? now;
        const start = vi.mocked(loadDocumentState).mock.calls.length;
        for (const frame of step.frames[link] ?? [])
          applyDocumentSnapshot(structuredClone(frame.snapshot));
        await tick();
        const phases = vi
          .mocked(loadDocumentState)
          .mock.calls.slice(start)
          .map(([, phase]) => phase ?? "shell");
        callsByStep[step.name] = phases;
        if (step.reads)
          pages.push({ name: step.name, applied: shown(), read: now });
      }
      expect(callsByStep[NEW_WORD]).toEqual(["full"]);
      expect(callsByStep["cut after a fix"]).toEqual([]);
      for (const { name, applied, read } of pages) {
        open(shareProjectKey(`${link}-fresh`), read);
        expect(applied, name).toEqual(shown());
      }
    },
  );

  it("asks for nothing on a pinned link", async () => {
    const { loads } = await follow("pinned");
    expect(loads).toEqual([]);
  });
});
