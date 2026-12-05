import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { describe, expect, it, vi } from "vitest";
import {
  cleanupE2eManifest,
  createE2eCleanupManifest,
  managedTmpWorkspace,
  ownedE2eManifestDirectory,
  reapOrphanedE2eManifests,
  registerE2eCleanupWorkspace,
} from "./cleanupManifest";
import { removeAfterTest, tempWorkspace } from "./testWorkspace";

describe("E2E cleanup manifest", () => {
  it("deduplicates registered managed workspaces and removes them after the run", async () => {
    const manifest = createE2eCleanupManifest();
    removeAfterTest(manifest.manifestDir);
    const first = tempWorkspace("sharecut-e2e-test-");
    const second = tempWorkspace("sharecut-e2e-test-");
    expect(registerE2eCleanupWorkspace(first, manifest.manifestPath)).toBe(
      true,
    );
    expect(registerE2eCleanupWorkspace(first, manifest.manifestPath)).toBe(
      true,
    );
    expect(registerE2eCleanupWorkspace(second, manifest.manifestPath)).toBe(
      true,
    );

    const registered = JSON.parse(
      fs.readFileSync(manifest.manifestPath, "utf8"),
    ) as { workspaces: string[] };
    expect(registered.workspaces).toEqual([first, second]);

    await cleanupE2eManifest(manifest);
    expect(fs.existsSync(first)).toBe(false);
    expect(fs.existsSync(second)).toBe(false);
    expect(fs.existsSync(manifest.manifestDir)).toBe(false);
  });

  it("keeps remaining paths when workspace removal fails", async () => {
    const manifest = createE2eCleanupManifest();
    removeAfterTest(manifest.manifestDir);
    const retained = tempWorkspace("sharecut-e2e-test-");
    expect(registerE2eCleanupWorkspace(retained, manifest.manifestPath)).toBe(
      true,
    );

    await expect(
      cleanupE2eManifest(manifest, () => {
        const error = new Error("permission denied") as NodeJS.ErrnoException;
        error.code = "EACCES";
        throw error;
      }),
    ).rejects.toThrow("permission denied");
    expect(fs.existsSync(manifest.manifestDir)).toBe(true);
    expect(JSON.parse(fs.readFileSync(manifest.manifestPath, "utf8"))).toEqual({
      workspaces: [retained],
      pid: process.pid,
    });
  });

  it("refuses a symlink alias before deriving a physical owned directory", () => {
    const manifest = createE2eCleanupManifest();
    const alias = path.join(
      os.tmpdir(),
      `sharecut-e2e-cleanup-alias-${process.pid}`,
    );
    fs.symlinkSync(manifest.manifestDir, alias, "dir");
    const aliasedManifest = path.join(alias, "workspaces.json");
    try {
      expect(managedTmpWorkspace(alias)).toBe(path.resolve(alias));
      expect(() => ownedE2eManifestDirectory(aliasedManifest)).toThrow(
        "private invocation",
      );
      expect(fs.realpathSync(alias)).toBe(
        fs.realpathSync(manifest.manifestDir),
      );
      expect(fs.existsSync(manifest.manifestPath)).toBe(true);
    } finally {
      fs.rmSync(alias, { recursive: true, force: true });
      fs.rmSync(manifest.manifestDir, { recursive: true, force: true });
    }
  });

  it("surfaces and retains a corrupt manifest", async () => {
    const manifest = createE2eCleanupManifest();
    removeAfterTest(manifest.manifestDir);
    fs.writeFileSync(manifest.manifestPath, "{truncated");

    await expect(cleanupE2eManifest(manifest)).rejects.toThrow(
      "cleanup manifest is invalid",
    );
    expect(fs.existsSync(manifest.manifestDir)).toBe(true);
    expect(fs.readFileSync(manifest.manifestPath, "utf8")).toBe("{truncated");
  });

  it("does not register a path outside the managed tmp prefix", () => {
    const manifest = createE2eCleanupManifest();
    removeAfterTest(manifest.manifestDir);
    expect(
      registerE2eCleanupWorkspace(
        path.join(os.tmpdir(), "outside"),
        manifest.manifestPath,
      ),
    ).toBe(false);
  });
});

describe("managedTmpWorkspace", () => {
  it("returns the resolved path of a sharecut-e2e- dir inside tmp", () => {
    const dir = path.join(os.tmpdir(), "x", "..", "sharecut-e2e-abc");
    expect(managedTmpWorkspace(dir)).toBe(
      path.join(path.resolve(os.tmpdir()), "sharecut-e2e-abc"),
    );
  });

  it("rejects tmp dirs without the sharecut-e2e- prefix", () => {
    expect(managedTmpWorkspace(path.join(os.tmpdir(), "other-abc"))).toBe(
      undefined,
    );
  });

  it("rejects sharecut-e2e- dirs outside tmp", () => {
    const outside = path.join(
      path.dirname(path.resolve(os.tmpdir())),
      "sharecut-e2e-abc",
    );
    expect(managedTmpWorkspace(outside)).toBe(undefined);
    expect(
      managedTmpWorkspace(path.join(os.tmpdir(), "..", "sharecut-e2e-abc")),
    ).toBe(undefined);
  });
});

describe("reapOrphanedE2eManifests", () => {
  it("cleans only a known dead run and retains live, legacy pid-less and unconfirmed runs", async () => {
    const root = tempWorkspace("sharecut-e2e-reaper-root-");
    const tmp = vi.spyOn(os, "tmpdir").mockReturnValue(root);
    const deadPid = 101;
    const livePid = 102;
    const unknownPid = 103;
    // All process results are modeled; the test never probes an actual PID.
    const probe = vi.spyOn(process, "kill").mockImplementation((pid) => {
      if (pid === deadPid) {
        throw Object.assign(new Error("no such process"), { code: "ESRCH" });
      }
      if (pid === unknownPid) {
        throw Object.assign(new Error("cannot confirm liveness"), {
          code: "EPERM",
        });
      }
      return true;
    });
    try {
      const fixture = (pid?: number) => {
        const manifest = createE2eCleanupManifest();
        const workspace = tempWorkspace("sharecut-e2e-test-");
        expect(
          registerE2eCleanupWorkspace(workspace, manifest.manifestPath),
        ).toBe(true);
        const record = {
          workspaces: [workspace],
          ...(pid === undefined ? {} : { pid }),
        };
        fs.writeFileSync(manifest.manifestPath, JSON.stringify(record));
        return { manifest, workspace, record };
      };
      const dead = fixture(deadPid);
      const live = fixture(livePid);
      const legacy = fixture();
      const unconfirmed = fixture(unknownPid);

      const deadDir = fs.realpathSync(dead.manifest.manifestDir);
      expect(await reapOrphanedE2eManifests()).toEqual([deadDir]);
      expect(probe).toHaveBeenCalledTimes(3);
      expect(probe.mock.calls).toEqual(
        expect.arrayContaining([
          [deadPid, 0],
          [livePid, 0],
          [unknownPid, 0],
        ]),
      );
      expect(fs.existsSync(dead.workspace)).toBe(false);
      expect(fs.existsSync(dead.manifest.manifestDir)).toBe(false);
      for (const retained of [live, legacy, unconfirmed]) {
        expect(fs.existsSync(retained.workspace)).toBe(true);
        expect(fs.existsSync(retained.manifest.manifestDir)).toBe(true);
        expect(
          JSON.parse(fs.readFileSync(retained.manifest.manifestPath, "utf8")),
        ).toEqual(retained.record);
      }
    } finally {
      probe.mockRestore();
      tmp.mockRestore();
    }
  });
});
