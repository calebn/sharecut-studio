#!/usr/bin/env node
import { fileURLToPath } from "node:url";
import { build } from "vite";
import { forbidE2eHooks } from "./check-bundle-no-e2e.ts";
import { forbidStoryModules } from "./check-bundle-no-stories.ts";
import { SIDE_EFFECT_RULES } from "./loadEffects.ts";
import {
  fewFilesPerScreen,
  type ModuleUsers,
  noteModuleUsers,
  stageGroups,
} from "./stageGroups.ts";

const reviewBootRetry = "review-boot-retry-v1";

const rolldownOptions = {
  input: {
    index: fileURLToPath(new URL("../index.html", import.meta.url)),
    [reviewBootRetry]: fileURLToPath(
      new URL("../src/stage/frame/reviewBootRetry.ts", import.meta.url),
    ),
  },
  treeshake: { moduleSideEffects: SIDE_EFFECT_RULES },
};

// Twice: the first build only shows which screens use which module.
const users: ModuleUsers = new Map();
await build({
  logLevel: "warn",
  build: { rolldownOptions, write: false, minify: false },
  plugins: [noteModuleUsers(users)],
});

await build({
  build: {
    rolldownOptions: {
      ...rolldownOptions,
      output: {
        entryFileNames: (chunk) =>
          chunk.name === reviewBootRetry
            ? "assets/app/[name].js"
            : "assets/[name]-[hash].js",
        codeSplitting: {
          groups: stageGroups(users),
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
