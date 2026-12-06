import { spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { parseArgs } from "node:util";
import {
  isProfileFixturePreset,
  profileFixtureArgs,
} from "../e2e/editorProfilePresets";
import { acquireE2ePortLease } from "../e2e/port";
import { runE2e } from "../e2e/runE2e";
import { parseSoakDurationSec } from "../e2e/soakHarness";

const { values } = parseArgs({
  options: {
    preset: { type: "string", default: "small" },
    repeat: { type: "string", default: "1" },
    out: { type: "string" },
    scene: { type: "string" },
    "duration-sec": { type: "string" },
    trace: { type: "boolean", default: false },
    "keep-fixture": { type: "boolean", default: false },
  },
});
const allScenes = [
  "clip",
  "boundary",
  "playback",
  "cold-waveform",
  "seek",
  "trim",
  "soak",
];
const defaultScenes = allScenes.filter(
  (name) => name !== "seek" && name !== "trim" && name !== "soak",
);
const selected = values.scene?.split(",");
const preset = values.preset ?? "small";
if (
  !values.out ||
  !isProfileFixturePreset(preset) ||
  !/^\d+$/.test(values.repeat!) ||
  Number(values.repeat) < 1 ||
  selected?.some((name) => !allScenes.includes(name))
)
  throw new Error(
    "Usage: profile:remaining -- --preset small|large|three-hour --repeat N --out NEW_DIRECTORY [--scene NAME[,NAME]] [--duration-sec SEC] [--trace] [--keep-fixture]",
  );
const durationSec =
  values["duration-sec"] !== undefined
    ? parseSoakDurationSec(values["duration-sec"])
    : selected?.includes("soak")
      ? parseSoakDurationSec(process.env.DAW_SOAK_DURATION_SEC)
      : undefined;
const output = path.resolve(values.out);
if (fs.existsSync(output))
  throw new Error(`Refusing to overwrite retained evidence: ${output}`);
fs.mkdirSync(output, { recursive: true });
const repo = path.resolve("../..");
let failed = false;
for (let repeat = 1; repeat <= Number(values.repeat); repeat++) {
  for (const scene of selected ?? defaultScenes) {
    const root = path.join(output, `run-${repeat}`, scene);
    const fixture = path.join(root, "fixture");
    fs.mkdirSync(root, { recursive: true });
    const args = [
      "run",
      "python",
      "scripts/build_large_project_fixture.py",
      "--out",
      fixture,
      "--tone-seconds",
      "20",
      ...profileFixtureArgs(preset),
    ];
    const built = spawnSync("uv", args, { cwd: repo, encoding: "utf8" });
    fs.writeFileSync(
      path.join(root, "fixture-build.log"),
      built.stdout + built.stderr,
    );
    if (built.status !== 0) {
      failed = true;
      continue;
    }
    if (scene === "cold-waveform")
      fs.rmSync(path.join(fixture, "artifacts", "peaks"), {
        recursive: true,
        force: true,
      });
    Object.assign(process.env, {
      DAW_E2E_PROJECT: path.join(fixture, "episode.sharecut"),
      DAW_PROFILE_OUT: root,
      DAW_PROFILE_SCENE: scene,
      DAW_PROFILE_TRACE: values.trace ? "1" : "",
      DAW_PROFILE_REPEAT: String(repeat),
      ...(durationSec !== undefined
        ? { DAW_SOAK_DURATION_SEC: String(durationSec) }
        : {}),
    });
    const leaseEnv = { ...process.env, DAW_E2E_PORT: undefined };
    const code = await runE2e(
      [
        "editor-workloads.spec.ts",
        "--retries=0",
        "--trace=off",
        `--output=${path.join(root, "playwright")}`,
      ],
      undefined,
      undefined,
      () => acquireE2ePortLease(leaseEnv),
    );
    failed ||= code !== 0;
    if (code === 0 && !values["keep-fixture"])
      fs.rmSync(fixture, { recursive: true, force: true });
  }
}
fs.writeFileSync(
  path.join(output, "invocation.json"),
  `${JSON.stringify({ values, scenes: selected ?? defaultScenes, status: failed ? "incomplete" : "complete" }, null, 2)}\n`,
);
process.exitCode = failed ? 1 : 0;
