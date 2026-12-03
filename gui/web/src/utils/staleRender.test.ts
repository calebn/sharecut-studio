import { describe, expect, it } from "vitest";
import { minimalProject, sampleTrack } from "../test/fixtures";
import {
  guestMixBehind,
  guestMixRebuilding,
  mixRebuildKey,
  reasonChipLabel,
  staleMixLabel,
  staleRenderBreakdown,
  wholeTrackReasonsForTrack,
} from "./staleRender";

describe("staleRenderBreakdown", () => {
  it("is fresh when nothing is out of date", () => {
    const b = staleRenderBreakdown(
      minimalProject({
        tracks: [
          {
            id: "host",
            label: "Host",
            role: "dialogue",
            speaker: null,
            gain_db: 0,
            muted: false,
            duration_sec: 60,
            fx_count: 0,
            stem_is_fresh: true,
          },
        ],
        render_status: {
          needs_rerender: false,
          reconciliation: { stale: false },
          premix: { exists: true, stale_vs_stems: false },
          invalidations: [],
        },
      }),
    );
    expect(b.stale).toBe(false);
    expect(b.summary).toBe("Mix up to date");
    expect(b.invalidations).toEqual([]);
  });

  it("keeps the mix up to date while only the transcript is out of date (#2362)", () => {
    const b = staleRenderBreakdown(
      minimalProject({
        tracks: [
          {
            id: "host",
            label: "Host",
            role: "dialogue",
            speaker: null,
            gain_db: 0,
            muted: false,
            duration_sec: 60,
            fx_count: 0,
            stem_is_fresh: true,
          },
        ],
        render_status: {
          needs_rerender: false,
          reconciliation: { stale: true },
          premix: { exists: true, stale_vs_stems: false },
          invalidations: [],
        },
      }),
    );
    expect(b.stale).toBe(false);
    expect(b.summary).toBe("Mix up to date");
    expect(b.reconcileStale).toBe(true);
    expect(b.detail).toBe("Transcript out of date");
    expect(mixRebuildKey(b)).toBeNull();
    expect(b.renderBehind).toBe(false);
  });

  it("does not call the transcript out of date when policy turns the reconcile off, and surfaces pending", () => {
    const build = (reconciliation: Record<string, unknown>) =>
      staleRenderBreakdown(
        minimalProject({
          tracks: [],
          render_status: {
            needs_rerender: false,
            reconciliation: { stale: true, ...reconciliation },
            premix: { exists: true, stale_vs_stems: false },
            invalidations: [],
          },
        }),
      );
    const off = build({ auto: false });
    expect(off.reconcileStale).toBe(false);
    expect(off.detail).toBeNull();
    expect(off.summary).toBe("Mix up to date");
    expect(build({ auto: true }).reconcileStale).toBe(true);
    expect(build({}).reconcileStale).toBe(true);
    expect(build({}).reconcilePending).toBe(false);
    expect(build({ pending: true }).reconcilePending).toBe(true);
    expect(build({ pending: true }).reconcileStale).toBe(false);
    expect(build({ pending: true }).detail).toBeNull();
    expect(build({ pending: false }).reconcilePending).toBe(false);
  });

  it("keeps stale and renderBehind the same whatever the transcript says", () => {
    for (const reconcile of [true, false]) {
      for (const needs of [true, false]) {
        const b = staleRenderBreakdown(
          minimalProject({
            tracks: [],
            render_status: {
              needs_rerender: needs,
              reconciliation: { stale: reconcile },
              premix: { exists: true, stale_vs_stems: needs },
              invalidations: [],
            },
          }),
        );
        expect(b.stale).toBe(b.renderBehind);
        expect(b.stale).toBe(needs);
      }
    }
  });

  it("treats a never-rendered project as fresh (#78)", () => {
    const b = staleRenderBreakdown(
      minimalProject({
        tracks: [],
        render_status: {
          // render_status_report: no premix file yet
          needs_rerender: true,
          reconciliation: { stale: false },
          premix: { exists: false, stale_vs_stems: false },
          invalidations: [],
        },
      }),
    );
    expect(b.stale).toBe(false);
    expect(b.summary).toBe("Mix up to date");
    expect(b.premixMissing).toBe(false);
  });

  it("keeps an empty track fresh despite its creation invalidation", () => {
    const b = staleRenderBreakdown(
      minimalProject({
        tracks: [
          {
            id: "host",
            label: "Host",
            role: "dialogue",
            speaker: null,
            gain_db: 0,
            muted: false,
            duration_sec: 0,
            fx_count: 0,
            stem_is_fresh: false,
          },
        ],
        render_status: {
          needs_rerender: true,
          reconciliation: { stale: true },
          premix: { exists: false },
          invalidations: [
            {
              id: "inv-1",
              track_ids: ["host"],
              timeline_start: null,
              timeline_end: null,
              reason: "other",
              at: "2026-01-01T00:00:00Z",
            },
          ],
        },
      }),
    );
    expect(b.stale).toBe(false);
    expect(b.summary).toBe("Mix up to date");
  });

  it("still flags a project with source media but no premix", () => {
    const b = staleRenderBreakdown(
      minimalProject({
        tracks: [
          {
            id: "host",
            label: "Host",
            role: "dialogue",
            speaker: null,
            gain_db: 0,
            muted: false,
            duration_sec: 60,
            fx_count: 0,
            stem_is_fresh: true,
            media_path: "/tmp/host.wav",
          },
        ],
        render_status: {
          needs_rerender: true,
          reconciliation: { stale: false },
          premix: { exists: false, stale_vs_stems: false },
          invalidations: [],
        },
      }),
    );
    expect(b.stale).toBe(true);
    expect(b.premixMissing).toBe(true);
    expect(staleMixLabel(b)).toBe("No mix yet");
    expect(b.summary).toBe("No mix yet");
    expect(b.detail).toBeNull();
  });

  it("labels an old mix as out of date and leaves its cause in the detail", () => {
    const b = staleRenderBreakdown(
      minimalProject({
        tracks: [sampleTrack({ stem_is_fresh: true })],
        render_status: {
          needs_rerender: true,
          reconciliation: { stale: false },
          premix: { exists: true, stale_vs_stems: true },
        },
      }),
    );
    expect(staleMixLabel(b)).toBe("Mix out of date");
    expect(b.detail).toBe("Mix preview behind stems");
  });

  it("flags a guest project with redacted media paths and unknown duration", () => {
    const b = staleRenderBreakdown(
      minimalProject({
        project_path: "",
        tracks: [
          {
            id: "host",
            label: "Host",
            role: "dialogue",
            speaker: null,
            gain_db: 0,
            muted: false,
            duration_sec: null,
            fx_count: 0,
            stem_is_fresh: true,
            has_source_audio: true,
            media_path: null,
          },
        ],
        render_status: {
          needs_rerender: true,
          reconciliation: { stale: false },
          premix: { exists: false },
        },
      }),
    );
    expect(b.stale).toBe(true);
    expect(b.premixMissing).toBe(true);
  });

  it("does not call a project fresh when a source clip moved onto an empty track", () => {
    const b = staleRenderBreakdown(
      minimalProject({
        tracks: [
          {
            id: "destination",
            label: "Destination",
            role: "dialogue",
            speaker: null,
            gain_db: 0,
            muted: false,
            duration_sec: null,
            fx_count: 0,
            stem_is_fresh: false,
            has_source_audio: false,
            media_path: null,
          },
        ],
        clips: {
          clip_count: 1,
          tracks: {
            destination: [
              {
                id: "moved",
                track_id: "destination",
                source_start: 0,
                source_end: 1,
                timeline_start: 0,
                timeline_end: 1,
                fade_in_ms: 0,
                fade_out_ms: 0,
                join_in_mode: "fade",
                source_id: "original-source",
                source_duration_sec: null,
                recording_key: null,
              },
            ],
          },
        },
        render_status: {
          needs_rerender: true,
          reconciliation: { stale: false },
          premix: { exists: false },
        },
      }),
    );
    expect(b.stale).toBe(true);
    expect(b.premixMissing).toBe(true);
  });

  it("exposes regional and whole-track invalidations", () => {
    const b = staleRenderBreakdown(
      minimalProject({
        tracks: [
          {
            id: "host",
            label: "Host",
            role: "dialogue",
            speaker: null,
            gain_db: 0,
            muted: false,
            duration_sec: 60,
            fx_count: 0,
            stem_is_fresh: false,
          },
          {
            id: "guest",
            label: "Guest",
            role: "dialogue",
            speaker: null,
            gain_db: 0,
            muted: false,
            duration_sec: 60,
            fx_count: 0,
            stem_is_fresh: false,
          },
        ],
        render_status: {
          needs_rerender: true,
          reconciliation: { stale: false },
          premix: { exists: true, stale_vs_stems: false },
          invalidations: [
            {
              id: "inv_1",
              track_ids: ["host"],
              timeline_start: 12,
              timeline_end: 14,
              reason: "cut",
              at: "2026-01-01T00:00:00Z",
            },
            {
              id: "inv_2",
              track_ids: ["guest"],
              timeline_start: null,
              timeline_end: null,
              reason: "fx",
              at: "2026-01-01T00:00:00Z",
            },
          ],
        },
      }),
    );
    expect(b.stale).toBe(true);
    expect(b.regionalOnlyTrackIds).toEqual(["host"]);
    expect(b.wholeTrackIds).toEqual(["guest"]);
    expect(wholeTrackReasonsForTrack(b, "guest")).toEqual(["fx"]);
    expect(wholeTrackReasonsForTrack(b, "host")).toEqual([]);
    expect(reasonChipLabel("fx")).toBe("FX");
    expect(b.summary).toContain("region");
  });

  it("spells out envelope and other reason chips in full words", () => {
    expect(reasonChipLabel("envelope")).toBe("Envelope");
    expect(reasonChipLabel("other")).toBe("Other");
  });

  it("carries the full envelope word into the summary", () => {
    const b = staleRenderBreakdown(
      minimalProject({
        tracks: [
          {
            id: "host",
            label: "Host",
            role: "dialogue",
            speaker: null,
            gain_db: 0,
            muted: false,
            duration_sec: 60,
            fx_count: 0,
            stem_is_fresh: false,
          },
        ],
        render_status: {
          needs_rerender: true,
          reconciliation: { stale: false },
          premix: { exists: true, stale_vs_stems: false },
          invalidations: [
            {
              id: "inv_env",
              track_ids: ["host"],
              timeline_start: null,
              timeline_end: null,
              reason: "envelope",
              at: "2026-01-01T00:00:00Z",
            },
          ],
        },
      }),
    );
    expect(b.summary).toContain("Envelope");
  });

  it("does not mark stale from invalidations alone when freshness says fresh", () => {
    const b = staleRenderBreakdown(
      minimalProject({
        tracks: [
          {
            id: "host",
            label: "Host",
            role: "dialogue",
            speaker: null,
            gain_db: 0,
            muted: false,
            duration_sec: 60,
            fx_count: 0,
            stem_is_fresh: true,
          },
        ],
        render_status: {
          needs_rerender: false,
          reconciliation: { stale: false },
          premix: { exists: true, stale_vs_stems: false },
          invalidations: [
            {
              id: "inv_stale_journal",
              track_ids: ["host"],
              timeline_start: 1,
              timeline_end: 2,
              reason: "cut",
              at: "2026-01-01T00:00:00Z",
            },
          ],
        },
      }),
    );
    expect(b.stale).toBe(false);
    expect(b.invalidations).toHaveLength(1);
    expect(b.summary).toBe("Mix up to date");
  });

  it("falls back to a generic 'Mix out of date' summary when stale has no explained parts", () => {
    const b = staleRenderBreakdown(
      minimalProject({
        tracks: [
          {
            id: "host",
            label: "Host",
            role: "dialogue",
            speaker: null,
            gain_db: 0,
            muted: false,
            duration_sec: 60,
            fx_count: 0,
            stem_is_fresh: true,
            media_path: "/tmp/host.wav",
          },
        ],
        render_status: {
          needs_rerender: true,
          reconciliation: { stale: false },
          premix: { exists: true, stale_vs_stems: false },
          invalidations: [],
        },
      }),
    );
    expect(b.stale).toBe(true);
    expect(b.summary).toBe("Mix out of date");
  });

  it("flags a premix mixed before a volume or mute change (#386)", () => {
    const b = staleRenderBreakdown(
      minimalProject({
        tracks: [
          {
            id: "host",
            label: "Host",
            role: "dialogue",
            speaker: null,
            gain_db: 0,
            fader_db: -3,
            muted: false,
            duration_sec: 60,
            fx_count: 0,
            stem_is_fresh: true,
          },
        ],
        render_status: {
          needs_rerender: true,
          reconciliation: { stale: false },
          premix: { exists: true, stale_vs_stems: false, stale_vs_mix: true },
          invalidations: [],
        },
      }),
    );
    expect(b.stale).toBe(true);
    expect(b.premixStaleVsMix).toBe(true);
    expect(b.staleTrackIds).toEqual([]);
    expect(b.summary).toBe("Volume or mute changed");
  });
});

describe("mixRebuildKey", () => {
  const project = (renderStatus: Record<string, unknown>) =>
    minimalProject({
      tracks: [sampleTrack({ id: "host", stem_is_fresh: true })],
      render_status: {
        needs_rerender: false,
        reconciliation: { stale: false },
        premix: { exists: true },
        ...renderStatus,
      },
    });
  const invalidation = (id: string) => ({
    id,
    track_ids: ["host"],
    timeline_start: null,
    timeline_end: null,
    reason: "cut",
    at: "2026-10-14T00:00:00Z",
  });

  it("is null when a rebuild has nothing to do", () => {
    expect(mixRebuildKey(staleRenderBreakdown(project({})))).toBeNull();
  });

  it("is null when only the transcript is out of date", () => {
    const b = staleRenderBreakdown(
      project({ reconciliation: { stale: true } }),
    );
    expect(b.stale).toBe(false);
    expect(b.renderBehind).toBe(false);
    expect(mixRebuildKey(b)).toBeNull();
  });

  it("changes with each new edit so a new change is told from a tried state", () => {
    const behind = { premix: { exists: true, stale_vs_stems: true } };
    const first = mixRebuildKey(
      staleRenderBreakdown(
        project({ ...behind, invalidations: [invalidation("a")] }),
      ),
    );
    const same = mixRebuildKey(
      staleRenderBreakdown(
        project({ ...behind, invalidations: [invalidation("a")] }),
      ),
    );
    const next = mixRebuildKey(
      staleRenderBreakdown(
        project({
          ...behind,
          invalidations: [invalidation("a"), invalidation("b")],
        }),
      ),
    );
    expect(first).not.toBeNull();
    expect(same).toBe(first);
    expect(next).not.toBe(first);
  });
});

describe("guestMixBehind", () => {
  const withPremix = (premix: {
    exists: boolean;
    is_stale?: boolean;
    stale_vs_stems?: boolean;
  }) =>
    minimalProject({
      render_status: {
        needs_rerender: true,
        reconciliation: { stale: true },
        premix,
      },
    });

  it("follows only the server's premix answer", () => {
    expect(guestMixBehind(withPremix({ exists: true, is_stale: true }))).toBe(
      true,
    );
    expect(guestMixBehind(withPremix({ exists: true, is_stale: false }))).toBe(
      false,
    );
  });

  it("reads an older server's payload without the answer as fresh", () => {
    expect(
      guestMixBehind(withPremix({ exists: true, stale_vs_stems: true })),
    ).toBe(false);
  });
});

describe("guestMixRebuilding", () => {
  const withPremix = (premix: {
    exists: boolean;
    rebuilding?: boolean;
    rebuilding_until?: number;
  }) =>
    minimalProject({
      render_status: {
        needs_rerender: true,
        reconciliation: { stale: false },
        premix,
      },
    });

  it("is true only while rebuilding is true and unexpired", () => {
    expect(guestMixRebuilding(withPremix({ exists: true }), 1000)).toBe(false);
    expect(
      guestMixRebuilding(withPremix({ exists: true, rebuilding: false }), 1000),
    ).toBe(false);
    expect(
      guestMixRebuilding(withPremix({ exists: true, rebuilding: true }), 1000),
    ).toBe(true);
    expect(
      guestMixRebuilding(
        withPremix({ exists: true, rebuilding: true, rebuilding_until: 1200 }),
        1000,
      ),
    ).toBe(true);
    expect(
      guestMixRebuilding(
        withPremix({ exists: true, rebuilding: true, rebuilding_until: 1000 }),
        1000,
      ),
    ).toBe(false);
  });
});
