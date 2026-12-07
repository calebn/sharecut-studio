import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createFakeSyncOpfs, loopbackSyncWriter } from "../test/fakeSyncOpfs";
import {
  prepareHostKeeperStorage,
  retryHostKeeperStorage,
} from "./hostKeeperStorage";
import { useRecordHostStore } from "./hostStore";
import type { SyncWriterClient } from "./keeper/syncWriterClient";
import { SyncWriterUnavailableError } from "./keeper/syncWriterProtocol";
import { OPFS_UNAVAILABLE_COPY, UPLOAD_SINK_ERROR_COPY } from "./types";

const shared = vi.hoisted(() => ({ current: null as unknown }));

vi.mock("./keeper/syncWriterClient", async (importOriginal) => {
  const actual =
    await importOriginal<typeof import("./keeper/syncWriterClient")>();
  return { ...actual, sharedKeeperSyncWriter: () => shared.current };
});

function failing(reason: "unsupported" | "failed", times = 1) {
  const fs = createFakeSyncOpfs();
  const loopback = loopbackSyncWriter(fs);
  let calls = 0;
  fs.install();
  shared.current = {
    ...loopback,
    probe: async (path: string) => {
      calls += 1;
      if (calls <= times) {
        throw new SyncWriterUnavailableError(reason);
      }
      await loopback.probe(path);
    },
  } as unknown as SyncWriterClient;
}

beforeEach(() => {
  useRecordHostStore.getState().setKeeperStorage(null, null);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("prepareHostKeeperStorage without createWritable", () => {
  it("opens the keeper store through the sync writer", async () => {
    failing("failed", 0);
    await expect(prepareHostKeeperStorage()).resolves.toBeDefined();
    expect(useRecordHostStore.getState().keeperStorageError).toBeNull();
  });

  it("names unsupported storage with the OPFS copy", async () => {
    failing("unsupported");
    await expect(prepareHostKeeperStorage()).rejects.toBeDefined();
    expect(useRecordHostStore.getState().keeperStorageError).toBe(
      OPFS_UNAVAILABLE_COPY,
    );
  });

  it("shows the retryable copy for a transient failure and then recovers on retry", async () => {
    failing("failed");
    await expect(prepareHostKeeperStorage()).rejects.toBeDefined();
    expect(useRecordHostStore.getState().keeperStorageError).toBe(
      UPLOAD_SINK_ERROR_COPY,
    );
    await expect(retryHostKeeperStorage()).resolves.toBeDefined();
    expect(useRecordHostStore.getState().keeperStorageError).toBeNull();
  });
});
