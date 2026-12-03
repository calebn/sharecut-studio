import fs from "node:fs";
import { test as base, expect } from "@playwright/test";
import { e2eProjectPath } from "./env";
import { switchE2eProject, withShareableProject } from "./shareableProject";

export const test = base.extend<{ isolatedProject: string }>({
  isolatedProject: async ({ baseURL }, use) => {
    const before = fs.readFileSync(e2eProjectPath);
    await withShareableProject(use, (projectPath) =>
      switchE2eProject(projectPath, baseURL),
    );
    expect(
      fs.readFileSync(e2eProjectPath).equals(before),
      "The suite project changed during an isolated scenario",
    ).toBe(true);
  },
});
