#!/usr/bin/env node
import { fileURLToPath } from "node:url";
import { build } from "vite";
import { forbidE2eHooks } from "./check-bundle-no-e2e.ts";
import { forbidStoryModules } from "./check-bundle-no-stories.ts";
import { fewFilesPerScreen, stageGroups } from "./stageGroups.ts";

const reviewBootRetry = "review-boot-retry-v1";

await build({
  build: {
    rolldownOptions: {
      input: {
        index: fileURLToPath(new URL("../index.html", import.meta.url)),
        [reviewBootRetry]: fileURLToPath(
          new URL("../src/stage/frame/reviewBootRetry.ts", import.meta.url),
        ),
      },
      output: {
        entryFileNames: (chunk) =>
          chunk.name === reviewBootRetry
            ? "assets/app/[name].js"
            : "assets/[name]-[hash].js",
        codeSplitting: {
          groups: stageGroups(),
          includeDependenciesRecursively: false,
        },
      },
    },
  },
  plugins: [
    forbidStoryModules(),
    fewFilesPerScreen(),
    ...(process.env.VITE_SHARECUT_E2E === "1" ? [] : [forbidE2eHooks()]),
  ],
});
