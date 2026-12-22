import { configDefaults, defineConfig } from "vitest/config";

const nodeTestFiles = [
  "src/utils/clipEdgePreview.test.ts",
  "src/edit/clipboard.test.ts",
  "src/edit/dragThreshold.test.ts",
  "src/edit/fadeLimits.test.ts",
  "src/edit/joinRender.test.ts",
  "src/edit/nudgeBoundaries.test.ts",
  "src/edit/rangeSelection.test.ts",
  "src/utils/ripplePreview.test.ts",
  "src/edit/rollLimits.test.ts",
  "src/utils/trimLimits.test.ts",
  "src/utils/time.test.ts",
  "src/utils/timebase.test.ts",
  "src/utils/zoom.test.ts",
  "src/utils/snap.test.ts",
  "src/utils/timelinePointer.test.ts",
  "src/utils/timelineViewport.test.ts",
  "src/audio/proxyMath.test.ts",
  "src/audio/wavHeader.encode.test.ts",
  "src/audio/transport/transportCore.test.ts",
  "src/audio/transport/transportPlan.test.ts",
  "src/audio/transport/transportClock.test.ts",
  "src/audio/transport/transportSupply.test.ts",
  "src/audio/transport/transportLayout.test.ts",
  "src/audio/transport/transportLayoutCrossfade.test.ts",
  "e2e/projectFileWords.test.ts",
  "src/record/inbox/**/*.test.ts",
];

/* Encrypts and hashes whole takes, several seconds each on a loaded runner. */
const inboxTestFiles = "src/record/inbox/**/*.test.ts";

export default defineConfig({
  test: {
    // Avoid process-per-file startup under endpoint scanning while preserving
    // per-file isolation and bounded parallelism.
    pool: "threads",
    maxWorkers: 4,
    projects: [
      {
        test: {
          name: "node",
          environment: "node",
          include: nodeTestFiles,
          setupFiles: [],
        },
      },
      {
        test: {
          name: "inbox",
          environment: "node",
          include: [inboxTestFiles],
          setupFiles: [],
          testTimeout: 60_000,
        },
      },
      {
        test: {
          name: "jsdom",
          environment: "jsdom",
          include: ["src/**/*.test.{ts,tsx}", "e2e/**/*.test.ts"],
          exclude: [
            ...configDefaults.exclude,
            ...nodeTestFiles,
            inboxTestFiles,
            "src/**/*.browser.test.tsx",
          ],
          setupFiles: ["./src/test/setup.ts"],
        },
      },
    ],
  },
});
