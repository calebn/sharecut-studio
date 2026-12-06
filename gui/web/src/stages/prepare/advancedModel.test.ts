import { describe, expect, it } from "vitest";
import { at, first, recordAt } from "../../test/at";
import { pipelineJobSnapshot } from "../../test/fixtures";
import { pipelineConfig } from "../../test/pipelineConfigFixture";
import {
  advancedGroups,
  paramPath,
  stagedLanguage,
  withParam,
  withStepSwitch,
} from "./advancedModel";

const cfg = pipelineConfig({
  defaults: {
    transcribe: { language: "en" },
    align: { large_move_sec: 1 },
    gate_fill: { fade_ms: 10 },
    tighten: { max_pause_sec: 1.2, enabled: false },
  },
  config: {
    transcribe: { language: "en" },
    align: { large_move_sec: 4 },
    gate_fill: { fade_ms: 10 },
    tighten: { max_pause_sec: 1.2, enabled: false },
  },
  enabled_steps: ["transcribe_tracks", "align_tracks", "fill_gate_holes"],
});

describe("advancedGroups", () => {
  it("lists only the steps that have a row, the sound scan under Find suggestions", () => {
    const groups = advancedGroups(cfg, null);
    expect(groups.map((g) => g.title)).toEqual([
      "Transcribe",
      "Line up tracks",
      "Clean and level",
      "Find suggestions",
    ]);
    expect(groups.flatMap((g) => g.steps.map((s) => s.id))).toEqual([
      "transcribe_tracks",
      "align_tracks",
      "extract_room_tone_beds",
      "fill_gate_holes",
      "analyze_fillers_pauses",
      "apply_sound_actions",
    ]);
  });

  it("reads switches from the enabled steps, and values with their defaults", () => {
    const steps = advancedGroups(cfg, null).flatMap((g) => g.steps);
    const byId = Object.fromEntries(steps.map((s) => [s.id, s]));
    expect(recordAt(byId, "fill_gate_holes").enabled).toBe(true);
    expect(recordAt(byId, "analyze_fillers_pauses").enabled).toBe(false);
    expect(recordAt(byId, "analyze_fillers_pauses").optional).toBe(true);
    expect(recordAt(byId, "align_tracks").params[0]).toMatchObject({
      kind: "scrub",
      value: 4,
      defaultValue: 1,
    });
    expect(recordAt(byId, "transcribe_tracks").params[0]).toMatchObject({
      kind: "language",
      value: "en",
    });
  });

  it("shows no language as Detect automatically", () => {
    const auto = pipelineConfig({
      config: { transcribe: { language: null } },
      defaults: { transcribe: { language: "en" } },
    });
    const language = first(
      first(first(advancedGroups(auto, null)).steps).params,
    );
    expect(language).toMatchObject({ value: "auto", defaultValue: "en" });
  });

  it("words the language help for an English default", () => {
    const language = first(
      first(first(advancedGroups(cfg, null)).steps).params,
    );
    expect(language).toMatchObject({ value: "en", defaultValue: "en" });
    expect(language.help).toBe(
      "What the speakers talk in. English is the default. For another language, choose it from the list. Use Detect automatically when the language varies.",
    );
  });

  describe("the language note", () => {
    const stale = (id: string, recorded = "en") => ({
      track_id: id,
      name: id,
      recorded,
    });
    const note = (status: Parameters<typeof advancedGroups>[3]) =>
      first(
        first(first(advancedGroups(cfg, null, undefined, status)).steps).params,
      );

    it("says nothing without a stale transcript", () => {
      expect(note(null)).not.toHaveProperty("note", expect.any(String));
      expect(
        note({ language: "es", stale: [], edited: [] }),
      ).not.toHaveProperty("note", expect.any(String));
    });

    it("counts the transcripts the next run re-transcribes", () => {
      expect(
        note({
          language: "es",
          stale: [stale("a"), stale("b"), stale("c")],
          edited: [],
        }),
      ).toMatchObject({
        note: "3 transcripts were made in English. The next run re-transcribes them in Spanish.",
      });
    });

    it("uses the singular for one transcript", () => {
      expect(
        note({ language: "es", stale: [stale("a")], edited: [] }),
      ).toMatchObject({
        note: "1 transcript was made in English. The next run re-transcribes it in Spanish.",
      });
    });

    it("names other languages when the transcripts differ", () => {
      expect(
        note({
          language: "es",
          stale: [stale("a"), stale("b", "de")],
          edited: [],
        }),
      ).toMatchObject({
        note: "2 transcripts were made in other languages. The next run re-transcribes them in Spanish.",
      });
    });

    it("leaves edited transcripts out of the count and says their fixes stay", () => {
      expect(
        note({
          language: "es",
          stale: [stale("a"), stale("b")],
          edited: [stale("b")],
        }),
      ).toMatchObject({
        note: "1 transcript was made in English. The next run re-transcribes it in Spanish. Hand fixes kept in English.",
      });
    });
  });

  it("reads the staged language, with no language as null", () => {
    expect(stagedLanguage({ transcribe: { language: "es" } })).toBe("es");
    expect(stagedLanguage({ transcribe: { language: null } })).toBeNull();
    expect(stagedLanguage({})).toBeNull();
  });

  it("carries the last result line of a step", () => {
    const job = pipelineJobSnapshot({
      steps: [
        {
          name: "fill_gate_holes",
          status: "ok",
          elapsed_sec: 1,
          error: null,
          summary: "12 gaps filled",
        },
      ],
    });
    const gaps = at(advancedGroups(cfg, job), 2).steps.find(
      (step) => step.id === "fill_gate_holes",
    );
    expect(gaps?.result).toBe("12 gaps filled");
  });
});

describe("the sound scan row", () => {
  const scan = (config = cfg, personal?: { soundScanStart: boolean }) =>
    at(at(advancedGroups(config, null, personal), 3).steps, 1);

  it("is the second optional step under Find suggestions, off unless the project turned it on", () => {
    expect(scan()).toMatchObject({
      id: "apply_sound_actions",
      name: "Apply sound actions",
      optional: true,
      enabled: false,
    });
  });

  it("names its cost in plain units, off or on", () => {
    expect(scan().result).toBe(
      "Off. Can take about 2½ minutes for 30 minutes of audio when analysis is needed.",
    );
    const on = {
      ...cfg,
      enabled_steps: [...cfg.enabled_steps, "apply_sound_actions"],
      config: { ...cfg.config, tighten: { apply_non_speech: true } },
    };
    expect(scan(on).result).toBe(
      "Can take about 2½ minutes for 30 minutes of audio when analysis is needed.",
    );
  });

  it("keeps the last run's result once it is on", () => {
    const on = {
      ...cfg,
      enabled_steps: [...cfg.enabled_steps, "apply_sound_actions"],
      config: { ...cfg.config, tighten: { apply_non_speech: true } },
    };
    const job = pipelineJobSnapshot({
      steps: [
        {
          name: "apply_sound_actions",
          status: "ok",
          elapsed_sec: 1,
          error: null,
          summary: "3 sounds lowered",
        },
      ],
    });
    expect(at(at(advancedGroups(on, job), 3).steps, 1).result).toBe(
      "3 sounds lowered",
    );
  });

  it("carries the person's own start choice, on unless they turned it off", () => {
    expect(scan().personal).toMatchObject({
      label: "New projects start with this",
      on: true,
    });
    expect(scan(cfg, { soundScanStart: false }).personal?.on).toBe(false);
    expect(scan().help).toContain(
      "Applies suggested sound actions during processing",
    );
  });

  it("has no personal setting on the other steps", () => {
    const others = advancedGroups(cfg, null)
      .flatMap((g) => g.steps)
      .filter((step) => step.id !== "apply_sound_actions");
    expect(others.every((step) => step.personal === undefined)).toBe(true);
  });

  it("moves the step and its gating setting together", () => {
    const on = withStepSwitch(cfg, "apply_sound_actions", true);
    expect(on.enabled_steps).toContain("apply_sound_actions");
    expect(on.config).toMatchObject({ tighten: { apply_non_speech: true } });
    const off = withStepSwitch(
      { ...cfg, enabled_steps: on.enabled_steps, config: on.config! },
      "apply_sound_actions",
      false,
    );
    expect(off.enabled_steps).not.toContain("apply_sound_actions");
    expect(off.config).toMatchObject({ tighten: { apply_non_speech: false } });
  });
});

describe("the room-tone bed switch", () => {
  const bed = (c: typeof cfg) =>
    advancedGroups(c, null)
      .flatMap((g) => g.steps)
      .find((step) => step.id === "extract_room_tone_beds");

  it("reads on by default and off once either the step or its setting is off", () => {
    const withBed = (extractBed: boolean, listed: boolean) => ({
      ...cfg,
      enabled_steps: listed
        ? [...cfg.enabled_steps, "extract_room_tone_beds"]
        : cfg.enabled_steps,
      config: { ...cfg.config, room_tone: { extract_bed: extractBed } },
    });
    expect(bed(withBed(true, true))).toMatchObject({
      optional: true,
      enabled: true,
    });
    expect(bed(withBed(false, true))?.enabled).toBe(false);
    expect(bed(withBed(true, false))?.enabled).toBe(false);
  });

  it("moves the step and its setting together", () => {
    const on = withStepSwitch(cfg, "extract_room_tone_beds", true);
    expect(on.enabled_steps).toContain("extract_room_tone_beds");
    expect(on.config).toMatchObject({ room_tone: { extract_bed: true } });
    const off = withStepSwitch(
      { ...cfg, enabled_steps: on.enabled_steps, config: on.config! },
      "extract_room_tone_beds",
      false,
    );
    expect(off.enabled_steps).not.toContain("extract_room_tone_beds");
    expect(off.config).toMatchObject({ room_tone: { extract_bed: false } });
  });
});

describe("edits", () => {
  it("finds the settings path of a step setting", () => {
    expect(paramPath("align_tracks", "max-move")).toBe("align.large_move_sec");
    expect(paramPath("align_tracks", "nope")).toBeNull();
    expect(paramPath("nope", "max-move")).toBeNull();
  });

  it("writes a value, and Detect automatically as no language", () => {
    expect(withParam(cfg.config, "align.large_move_sec", 6)).toMatchObject({
      align: { large_move_sec: 6 },
    });
    expect(withParam(cfg.config, "transcribe.language", "auto")).toMatchObject({
      transcribe: { language: null },
    });
    expect(withParam(cfg.config, "transcribe.language", "fr")).toMatchObject({
      transcribe: { language: "fr" },
    });
  });

  it("switches a step on or off", () => {
    expect(withStepSwitch(cfg, "fill_gate_holes", false)).toEqual({
      enabled_steps: ["transcribe_tracks", "align_tracks"],
    });
  });

  it("turns tighten on and off with the steps that gate it", () => {
    const on = withStepSwitch(cfg, "analyze_fillers_pauses", true);
    expect(on.enabled_steps).toContain("analyze_fillers_pauses");
    expect(on.config).toMatchObject({ tighten: { enabled: true } });
    const off = withStepSwitch(
      { ...cfg, enabled_steps: on.enabled_steps, config: on.config! },
      "analyze_fillers_pauses",
      false,
    );
    expect(off.config).toMatchObject({ tighten: { enabled: false } });
  });
});
