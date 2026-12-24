import path from "node:path";
import { ownedE2eManifestDirectory } from "./e2e/cleanupManifest";
import { e2eBaseURL, e2ePort, repoRoot } from "./e2e/env";
import { guiCommand } from "./e2e/guiCommand";
import { CHROMIUM_FAKE_MEDIA_ARGS, withLaunchArgs } from "./e2e/launchOptions";
import { e2eRuntimeEnv } from "./e2e/runtimeEnv";
import base from "./playwright.config";

const manifestPath = process.env.DAW_E2E_CLEANUP_MANIFEST;
if (!manifestPath) throw new Error("E2E cleanup manifest is required");
const directory = ownedE2eManifestDirectory(manifestPath);
const baseConfig = Array.isArray(base) ? base[0]! : base;
const webServer = Array.isArray(baseConfig.webServer)
  ? baseConfig.webServer[0]!
  : baseConfig.webServer!;
const env = {
  ...e2eRuntimeEnv(process.env, `${process.pid}-${e2ePort}`),
  DAW_E2E_PROJECT: webServer.env!.DAW_E2E_PROJECT!,
  PODCAST_VIDEO: "1",
  PODCAST_RELAY_CONFIG: path.join(directory, "relay.yaml"),
};

const ci = Boolean(process.env.CI);
const command = [
  ...(ci ? [] : ["uv", "run", "--extra", "gui"]),
  "python",
  "-m",
  "tests.fake_s3_runner",
  "--dir",
  JSON.stringify(directory),
  "--origin",
  e2eBaseURL,
  "--",
  ...guiCommand({
    ci: true,
    host: "127.0.0.1",
    port: e2ePort,
    pinProject: false,
    projectPath: "",
  }),
].join(" ");

export default {
  ...baseConfig,
  testDir: "./e2e-video-upload",
  use: {
    ...baseConfig.use,
    launchOptions: withLaunchArgs(
      baseConfig.use?.launchOptions,
      CHROMIUM_FAKE_MEDIA_ARGS,
    ),
  },
  webServer: {
    ...webServer,
    command,
    cwd: repoRoot,
    env,
    reuseExistingServer: false,
  },
};
