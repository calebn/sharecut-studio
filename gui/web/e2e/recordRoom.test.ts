import fs from "node:fs";
import path from "node:path";
import { describe, expect, it, vi } from "vitest";
import { encodePcmWav } from "../src/audio/wavHeader";
import { hostWithResponse } from "./hostRequestFakes";
import {
  clickHostTransport,
  createRecordRoom,
  currentTake,
  E2E_AUDIO_RESERVE_BYTES,
  ensureHostRecordCommand,
  expectRemintRefused,
  type HostRecordSnapshot,
  hostRecordConnected,
  hostRecordSnapshot,
  LandingPendingError,
  landedTrackPeak,
  landedTrackPeakOrPending,
  markSharecutE2e,
  openRecordLink,
  recordLinkPath,
} from "./recordRoom";
import { tempWorkspace } from "./testWorkspace";

const room = {
  session_id: "sess-1",
  guest: { token: "guest-token" },
  producer: { token: "producer-token" },
};

describe("createRecordRoom", () => {
  it("posts the project path and returns the room", async () => {
    const { page, post } = hostWithResponse(true, { room });
    await expect(createRecordRoom(page as never, "/p/x.json")).resolves.toEqual(
      room,
    );
    expect(post).toHaveBeenCalledWith("/api/shares/record", {
      data: { path: "/p/x.json" },
    });
  });

  it("fails with the server body when the share is rejected", async () => {
    const { page } = hostWithResponse(false, { detail: "no project" });
    await expect(createRecordRoom(page as never, "/p/x.json")).rejects.toThrow(
      /no project/,
    );
  });
});

describe("record links", () => {
  it("builds an E2E-enabled record link and navigates to it", async () => {
    expect(recordLinkPath("a b")).toBe("/rec/a%20b?e2e=1");
    const goto = vi.fn(async () => ({}));
    await openRecordLink({ goto } as never, "guest-token");
    expect(goto).toHaveBeenCalledWith("/rec/guest-token?e2e=1");
  });

  it("reloads a page that is already on the link", async () => {
    const goto = vi.fn(async () => null);
    const reload = vi.fn(async () => null);
    await openRecordLink({ goto, reload } as never, "guest-token");
    expect(reload).toHaveBeenCalledOnce();
  });

  it("adds the room's keys from the host page that made it (#6557)", async () => {
    const keyed = { ...room, guest: { token: "keyed-guest" } };
    const { page } = hostWithResponse(true, { room: keyed });
    const evaluate = vi.fn(async () => "#e2ee=abc.def");
    Object.assign(page, { evaluate, isClosed: () => false });
    await createRecordRoom(page as never, "/p/x.json");
    const goto = vi.fn(async () => ({}));
    await openRecordLink({ goto } as never, "keyed-guest");
    expect(goto).toHaveBeenCalledWith("/rec/keyed-guest?e2e=1#e2ee=abc.def");
    expect(evaluate).toHaveBeenCalledWith(expect.any(Function), "sess-1");
  });
});

/**
 * A host fake whose `/api/record/state` GETs return successive entries of
 * `states` (sticking on the last one), and whose `/api/record/command` POST
 * resolves with `post`. A string entry is a minimal snapshot in that state; an
 * object entry is returned as the whole snapshot.
 */
function hostWithRecordStates(
  states: Array<string | HostRecordSnapshot>,
  post: { ok: boolean; body?: unknown } = { ok: true },
) {
  let call = 0;
  const get = vi.fn(async () => {
    const entry = states[Math.min(call, states.length - 1)];
    call += 1;
    const snapshot: HostRecordSnapshot =
      typeof entry === "string"
        ? {
            state: entry,
            session_id: "s",
            take_index: 0,
            recording_ms: 0,
            participants: [],
          }
        : entry;
    return {
      ok: () => true,
      status: () => 200,
      text: async () => JSON.stringify(snapshot),
      json: async () => snapshot,
    };
  });
  const postFn = vi.fn(async () => ({
    ok: () => post.ok,
    text: async () => JSON.stringify(post.body ?? {}),
    json: async () => post.body ?? {},
  }));
  return { page: { request: { get, post: postFn } }, get, post: postFn };
}

describe("ensureHostRecordCommand", () => {
  it("returns without posting when already in state", async () => {
    const { page, post } = hostWithRecordStates(["recording"], { ok: true });
    await ensureHostRecordCommand(
      page as never,
      "/p/x.json",
      "Start",
      "recording",
    );
    expect(post).not.toHaveBeenCalled();
  });

  it("posts the command then polls until the state arrives", async () => {
    const { page, post } = hostWithRecordStates(
      ["stopped", "stopped", "recording"],
      { ok: true },
    );
    await ensureHostRecordCommand(
      page as never,
      "/p/x.json",
      "Start",
      "recording",
    );
    expect(post).toHaveBeenCalledTimes(1);
    expect(post).toHaveBeenCalledWith("/api/record/command", {
      data: { path: "/p/x.json", command_type: "Start", payload: {} },
    });
  });

  it("tolerates a rejected POST when the state was reached by a race", async () => {
    const { page, post } = hostWithRecordStates(["stopped", "recording"], {
      ok: false,
      body: { detail: "busy" },
    });
    await ensureHostRecordCommand(
      page as never,
      "/p/x.json",
      "Start",
      "recording",
    );
    expect(post).toHaveBeenCalledTimes(1);
  });

  it("rejects with the server body when the POST fails and state never arrives", async () => {
    const { page } = hostWithRecordStates(["stopped", "stopped"], {
      ok: false,
      body: { detail: "busy" },
    });
    await expect(
      ensureHostRecordCommand(page as never, "/p/x.json", "Start", "recording"),
    ).rejects.toThrow(/busy/);
  });
});

describe("clickHostTransport", () => {
  function listenerHost(page: object) {
    const handlers = new Map<string, (req: unknown) => void>();
    const on = vi.fn((event: string, fn: (req: unknown) => void) => {
      handlers.set(event, fn);
    });
    const off = vi.fn();
    const startPost = () => {
      const req = {
        method: () => "POST",
        url: () => "http://localhost/api/record/command",
      };
      handlers.get("request")?.(req);
      return req;
    };
    const finishPost = (req: unknown) => {
      handlers.get("requestfinished")?.(req);
    };
    const failPost = (req: unknown) => {
      handlers.get("requestfailed")?.(req);
    };
    const firePost = () => {
      const req = startPost();
      finishPost(req);
    };
    const expectDetached = () => {
      for (const event of ["request", "requestfinished", "requestfailed"]) {
        const registered = handlers.get(event);
        expect(registered).toBeTypeOf("function");
        expect(off).toHaveBeenCalledWith(event, registered);
      }
    };
    return {
      host: { ...page, on, off },
      on,
      off,
      startPost,
      finishPost,
      failPost,
      firePost,
      expectDetached,
    };
  }

  it("returns without requiring a POST when the click reaches the state", async () => {
    const { page, post } = hostWithRecordStates(["recording"], { ok: true });
    const { host, expectDetached } = listenerHost(page);
    const button = { click: vi.fn(async () => {}) };
    await clickHostTransport(
      host as never,
      button as never,
      "/p/x.json",
      "Start",
      "recording",
    );
    expect(button.click).toHaveBeenCalledTimes(1);
    expect(post).not.toHaveBeenCalled();
    expectDetached();
  });

  it("confirms the UI POST and then waits for the state", async () => {
    const { page, post } = hostWithRecordStates(["stopped", "recording"], {
      ok: true,
    });
    const { host, firePost, expectDetached } = listenerHost(page);
    const button = { click: vi.fn(async () => firePost()) };
    await clickHostTransport(
      host as never,
      button as never,
      "/p/x.json",
      "Start",
      "recording",
    );
    expect(post).not.toHaveBeenCalled();
    expectDetached();
  });

  it("rejects and detaches the listener when the UI never POSTs the command", async () => {
    const { page } = hostWithRecordStates(["stopped", "stopped"], {
      ok: true,
    });
    const { host, expectDetached } = listenerHost(page);
    const button = { click: vi.fn(async () => {}) };
    await expect(
      clickHostTransport(
        host as never,
        button as never,
        "/p/x.json",
        "Start",
        "recording",
        { postTimeout: 50 },
      ),
    ).rejects.toThrow(/did not POST \/api\/record\/command/);
    expectDetached();
  });

  it("waits for an in-flight UI POST to finish before issuing the fallback command", async () => {
    const { page, get, post } = hostWithRecordStates(
      ["lobby", "lobby", "recording"],
      { ok: true },
    );
    const { host, off, startPost, finishPost, expectDetached } =
      listenerHost(page);
    let inFlightReq: unknown;
    const button = {
      click: vi.fn(async () => {
        inFlightReq = startPost();
      }),
    };
    const run = clickHostTransport(
      host as never,
      button as never,
      "/p/x.json",
      "Start",
      "recording",
      { postTimeout: 500 },
    );
    await vi.waitFor(() => expect(get).toHaveBeenCalledTimes(1));
    await new Promise<void>((resolve) => setTimeout(resolve, 25));
    expect(post).not.toHaveBeenCalled();
    expect(off).not.toHaveBeenCalled();

    finishPost(inFlightReq);
    await run;
    expect(post).toHaveBeenCalledTimes(1);
    expectDetached();
  });

  it("settles cleanly when an in-flight UI POST fails", async () => {
    const { page, get, post } = hostWithRecordStates(
      ["lobby", "lobby", "recording"],
      { ok: true },
    );
    const { host, startPost, failPost, expectDetached } = listenerHost(page);
    let inFlightReq: unknown;
    const button = {
      click: vi.fn(async () => {
        inFlightReq = startPost();
      }),
    };
    const run = clickHostTransport(
      host as never,
      button as never,
      "/p/x.json",
      "Start",
      "recording",
      { postTimeout: 500 },
    );
    await vi.waitFor(() => expect(get).toHaveBeenCalledTimes(1));
    failPost(inFlightReq);
    await run;
    expect(post).toHaveBeenCalledTimes(1);
    expectDetached();
  });

  it("rejects and detaches all listeners when an in-flight UI POST never settles", async () => {
    const { page, post } = hostWithRecordStates(["lobby", "lobby"], {
      ok: true,
    });
    const { host, startPost, expectDetached } = listenerHost(page);
    const button = {
      click: vi.fn(async () => {
        startPost();
      }),
    };
    await expect(
      clickHostTransport(
        host as never,
        button as never,
        "/p/x.json",
        "Start",
        "recording",
        { postTimeout: 50 },
      ),
    ).rejects.toThrow(/POST \/api\/record\/command did not settle/);
    expect(post).not.toHaveBeenCalled();
    expectDetached();
  });

  it("waits for an in-flight UI POST on the fast path before returning", async () => {
    const { page, get, post } = hostWithRecordStates(["recording"], {
      ok: true,
    });
    const { host, off, startPost, finishPost, expectDetached } =
      listenerHost(page);
    let inFlightReq: unknown;
    const button = {
      click: vi.fn(async () => {
        inFlightReq = startPost();
      }),
    };
    const run = clickHostTransport(
      host as never,
      button as never,
      "/p/x.json",
      "Start",
      "recording",
      { postTimeout: 500 },
    );
    await vi.waitFor(() => expect(get).toHaveBeenCalledTimes(1));
    await new Promise<void>((resolve) => setTimeout(resolve, 25));
    expect(off).not.toHaveBeenCalled();

    finishPost(inFlightReq);
    await run;
    expect(post).not.toHaveBeenCalled();
    expectDetached();
  });
});

describe("markSharecutE2e", () => {
  it("sets the E2E window flag before page scripts run", async () => {
    const addInitScript = vi.fn(
      async (script: (arg: number) => void, arg: number) => script(arg),
    );
    const target = window as unknown as Record<string, unknown>;
    delete target.__SHARECUT_E2E;
    target.PressureObserver = class {};
    await markSharecutE2e({ addInitScript } as never);
    expect(target.__SHARECUT_E2E).toBe(true);
    expect(target.__SHARECUT_E2E_AUDIO_RESERVE_BYTES).toBe(
      E2E_AUDIO_RESERVE_BYTES,
    );
    expect(target.PressureObserver).toBeUndefined();
    delete target.__SHARECUT_E2E;
    delete target.__SHARECUT_E2E_AUDIO_RESERVE_BYTES;
  });
});

function writeProject(
  dir: string,
  overrides: {
    tracks?: Array<{ id: string; label?: string }>;
    clips?: Array<{
      track_id: string;
      source_id: string | null;
      timeline_start: number;
      source_start: number;
      source_end: number;
    }>;
    sources?: Array<{ id: string; path: string }>;
  } = {},
): string {
  const projectPath = path.join(dir, "episode.sharecut");
  const project = {
    sources: overrides.sources ?? [
      { id: "s1", path: "raw/a.wav" },
      { id: "s2", path: "raw/b.wav" },
    ],
    timeline: {
      tracks: overrides.tracks ?? [{ id: "t1", label: "Ava" }],
      clips: overrides.clips ?? [
        {
          track_id: "t1",
          source_id: "s1",
          timeline_start: 0,
          source_start: 0,
          source_end: 1,
        },
        {
          track_id: "t1",
          source_id: "s2",
          timeline_start: 1,
          source_start: 0,
          source_end: 1,
        },
      ],
    },
  };
  fs.writeFileSync(projectPath, JSON.stringify(project));
  return projectPath;
}

function writeRawWavs(dir: string): void {
  fs.mkdirSync(path.join(dir, "raw"), { recursive: true });
  fs.writeFileSync(
    path.join(dir, "raw", "a.wav"),
    encodePcmWav(Int16Array.of(0, 8192, -16384)),
  );
  fs.writeFileSync(
    path.join(dir, "raw", "b.wav"),
    encodePcmWav(Int16Array.of(0, 0, 0)),
  );
}

describe("landedTrackPeak", () => {
  it("resolves the peak across every landed source on the track", async () => {
    const dir = tempWorkspace("landed-peak-");
    writeRawWavs(dir);
    const projectPath = writeProject(dir);
    await expect(landedTrackPeak(projectPath, "Ava")).resolves.toBeCloseTo(
      0.5,
      6,
    );
  });

  it("rejects for a label with no landed track", async () => {
    const dir = tempWorkspace("landed-peak-");
    writeRawWavs(dir);
    const projectPath = writeProject(dir);
    await expect(landedTrackPeak(projectPath, "Nobody")).rejects.toThrow(
      /no landed track labelled/,
    );
    await expect(landedTrackPeak(projectPath, "Nobody")).rejects.toBeInstanceOf(
      LandingPendingError,
    );
  });

  it("rejects a clip with a null source_id", async () => {
    const dir = tempWorkspace("landed-peak-");
    writeRawWavs(dir);
    const projectPath = writeProject(dir, {
      clips: [
        {
          track_id: "t1",
          source_id: null,
          timeline_start: 0,
          source_start: 0,
          source_end: 1,
        },
      ],
    });
    await expect(landedTrackPeak(projectPath, "Ava")).rejects.toThrow(
      /has no source_id/,
    );
  });

  it("rejects when a clip's source is not under raw/", async () => {
    const dir = tempWorkspace("landed-peak-");
    writeRawWavs(dir);
    const projectPath = writeProject(dir, {
      sources: [{ id: "s1", path: "other/a.wav" }],
      clips: [
        {
          track_id: "t1",
          source_id: "s1",
          timeline_start: 0,
          source_start: 0,
          source_end: 1,
        },
      ],
    });
    await expect(landedTrackPeak(projectPath, "Ava")).rejects.toThrow(
      /not under raw\//,
    );
  });

  it("rejects a raw/ path that escapes raw/ via ..", async () => {
    const dir = tempWorkspace("landed-peak-");
    writeRawWavs(dir);
    const projectPath = writeProject(dir, {
      sources: [{ id: "s1", path: "raw/../../a.wav" }],
      clips: [
        {
          track_id: "t1",
          source_id: "s1",
          timeline_start: 0,
          source_start: 0,
          source_end: 1,
        },
      ],
    });
    await expect(landedTrackPeak(projectPath, "Ava")).rejects.toThrow(
      /not under raw\//,
    );
  });

  it("rejects when a source file is missing", async () => {
    const dir = tempWorkspace("landed-peak-");
    fs.mkdirSync(path.join(dir, "raw"), { recursive: true });
    fs.writeFileSync(
      path.join(dir, "raw", "a.wav"),
      encodePcmWav(Int16Array.of(0)),
    );
    // raw/b.wav is never written.
    const projectPath = writeProject(dir);
    await expect(landedTrackPeak(projectPath, "Ava")).rejects.toThrow();
  });

  it("rejects for a track with no clips", async () => {
    const dir = tempWorkspace("landed-peak-");
    writeRawWavs(dir);
    const projectPath = writeProject(dir, { clips: [] });
    await expect(landedTrackPeak(projectPath, "Ava")).rejects.toThrow(
      /no landed clips/,
    );
    await expect(landedTrackPeak(projectPath, "Ava")).rejects.toBeInstanceOf(
      LandingPendingError,
    );
  });
});

describe("landedTrackPeakOrPending", () => {
  it("resolves the landed peak", async () => {
    const dir = tempWorkspace("landed-peak-");
    writeRawWavs(dir);
    writeProject(dir);
    await expect(
      landedTrackPeakOrPending(path.join(dir, "episode.sharecut"), "Ava"),
    ).resolves.toBeCloseTo(0.5, 6);
  });

  it("resolves to 0 when the project file does not exist yet", async () => {
    const dir = tempWorkspace("landed-peak-");
    await expect(
      landedTrackPeakOrPending(path.join(dir, "episode.sharecut"), "Ava"),
    ).resolves.toBe(0);
  });

  it("resolves to 0 for a half-written project JSON", async () => {
    const dir = tempWorkspace("landed-peak-");
    const projectPath = path.join(dir, "episode.sharecut");
    fs.writeFileSync(projectPath, "{");
    await expect(landedTrackPeakOrPending(projectPath, "Ava")).resolves.toBe(0);
  });

  it("resolves to 0 before the track lands", async () => {
    const dir = tempWorkspace("landed-peak-");
    writeRawWavs(dir);
    const projectPath = writeProject(dir);
    await expect(landedTrackPeakOrPending(projectPath, "Nobody")).resolves.toBe(
      0,
    );
  });

  it("resolves to 0 before clips land", async () => {
    const dir = tempWorkspace("landed-peak-");
    writeRawWavs(dir);
    const projectPath = writeProject(dir, { clips: [] });
    await expect(landedTrackPeakOrPending(projectPath, "Ava")).resolves.toBe(0);
  });

  it("resolves to 0 while a raw/ WAV is missing", async () => {
    const dir = tempWorkspace("landed-peak-");
    fs.mkdirSync(path.join(dir, "raw"), { recursive: true });
    const projectPath = writeProject(dir);
    await expect(landedTrackPeakOrPending(projectPath, "Ava")).resolves.toBe(0);
  });

  it("rethrows a null source_id", async () => {
    const dir = tempWorkspace("landed-peak-");
    writeRawWavs(dir);
    const projectPath = writeProject(dir, {
      clips: [
        {
          track_id: "t1",
          source_id: null,
          timeline_start: 0,
          source_start: 0,
          source_end: 1,
        },
      ],
    });
    await expect(landedTrackPeakOrPending(projectPath, "Ava")).rejects.toThrow(
      /has no source_id/,
    );
  });

  it("rethrows a source outside raw/", async () => {
    const dir = tempWorkspace("landed-peak-");
    writeRawWavs(dir);
    const projectPath = writeProject(dir, {
      sources: [{ id: "s1", path: "other/a.wav" }],
      clips: [
        {
          track_id: "t1",
          source_id: "s1",
          timeline_start: 0,
          source_start: 0,
          source_end: 1,
        },
      ],
    });
    await expect(landedTrackPeakOrPending(projectPath, "Ava")).rejects.toThrow(
      /not under raw\//,
    );
  });
});

describe("currentTake", () => {
  it("returns the take matching take_index", () => {
    const takes = [
      { take_index: 0, pauses: [] },
      {
        take_index: 1,
        pauses: [{ seq: 1, pause_wall_ms: 0, resume_wall_ms: null }],
      },
    ];
    const snapshot = {
      session_id: "s",
      take_index: 1,
      recording_ms: 0,
      participants: [],
      takes,
    } satisfies HostRecordSnapshot;
    expect(currentTake(snapshot)).toEqual(takes[1]);
  });

  it("throws when the snapshot has no matching take", () => {
    const snapshot = {
      session_id: "s",
      take_index: 2,
      recording_ms: 0,
      participants: [],
      takes: [],
    } satisfies HostRecordSnapshot;
    expect(() => currentTake(snapshot)).toThrow(
      /no open take in record snapshot/,
    );
  });
});

describe("hostRecordSnapshot", () => {
  it("fails clearly on 204 No Content instead of parsing an empty body", async () => {
    const get = vi.fn(async () => ({
      ok: () => true,
      status: () => 204,
      text: async () => "",
      json: async () => {
        throw new SyntaxError("Unexpected end of JSON input");
      },
    }));
    await expect(
      hostRecordSnapshot({ request: { get } } as never, "/p/x.json"),
    ).rejects.toThrow(/204/);
  });
});

describe("hostRecordConnected", () => {
  it("is true when the host participant is connected", async () => {
    const { page } = hostWithRecordStates([
      {
        session_id: "s",
        take_index: 0,
        recording_ms: 0,
        participants: [
          { participant_id: "p_host", display_name: "Host", connected: true },
        ],
      },
    ]);
    await expect(hostRecordConnected(page as never, "/p/x.json")).resolves.toBe(
      true,
    );
  });

  it("is false when the host participant is disconnected", async () => {
    const { page } = hostWithRecordStates([
      {
        session_id: "s",
        take_index: 0,
        recording_ms: 0,
        participants: [
          { participant_id: "p_host", display_name: "Host", connected: false },
        ],
      },
    ]);
    await expect(hostRecordConnected(page as never, "/p/x.json")).resolves.toBe(
      false,
    );
  });

  it("is false when the host participant is missing", async () => {
    const { page } = hostWithRecordStates([
      {
        session_id: "s",
        take_index: 0,
        recording_ms: 0,
        participants: [],
      },
    ]);
    await expect(hostRecordConnected(page as never, "/p/x.json")).resolves.toBe(
      false,
    );
  });
});

describe("expectRemintRefused", () => {
  it("passes when the remint is refused with 409", async () => {
    const { page } = hostWithResponse(
      false,
      {
        detail:
          "A take is open (REC/PAUSED). Stop it before minting a new room.",
      },
      409,
    );
    await expect(
      expectRemintRefused(page as never, "/p/x.json"),
    ).resolves.toBeUndefined();
  });

  it("fails when the remint is not refused", async () => {
    const { page } = hostWithResponse(true, { room: {} });
    await expect(
      expectRemintRefused(page as never, "/p/x.json"),
    ).rejects.toThrow();
  });
});
