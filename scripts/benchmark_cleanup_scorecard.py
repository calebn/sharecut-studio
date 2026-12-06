"""Opt-in cleanup null test and blinded listening pack using production DSP."""

from __future__ import annotations

import argparse
import csv
import json
import math
import random
import shutil
import sys
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

from podcast_mcp.config.defaults import bundled_defaults
from podcast_mcp.effects.presets import apply_preset_to_chain, resolve_presets
from podcast_mcp.engines import FFmpegEngine
from podcast_mcp.models import EpisodeProject, MediaAsset, Track
from podcast_mcp.pipeline.helpers import ensure_dialogue_clips
from podcast_mcp.pipeline.steps import balance_tracks, clean_audio, compress_tracks
from podcast_mcp.util.atomic_json import load_json_object, write_json_atomic
from podcast_mcp.util.binaries import resolve_ffmpeg_pair
from podcast_mcp.util.hashing import sha256_file, short_digest
from podcast_mcp.util.wav import open_wav

PROPOSED_NULL_DB = -60.0
PROPOSED_LISTENING_COUNT = 10
PROPOSED_PREFERRED_COUNT = 8
ARTIFACTS = ("warble", "pumping", "metallic_tone", "swallowed_onset")
ANSWER_FIELDS = ("pair_id", "prefer", *(f"{kind}_{side}" for side in (1, 2) for kind in ARTIFACTS))
CLEANUP_PRESETS = {"noise_reduction", "noise_reduction_heavy", "noise_reduction_rnnoise", "gate"}


@dataclass(frozen=True)
class ClipInput:
    id: str
    path: Path
    kind: str
    presets: tuple[str, ...]


@dataclass(frozen=True)
class WavInfo:
    sample_rate: int
    frames: int
    channels: int
    sample_width_bytes: int


def read_pcm(path: Path) -> tuple[WavInfo, NDArray[np.float64]]:
    with open_wav(path) as reader:
        info = WavInfo(
            reader.getframerate(), reader.getnframes(), reader.getnchannels(), reader.getsampwidth()
        )
        if info.channels != 1 or info.sample_width_bytes != 2 or info.frames <= 0:
            raise ValueError(f"Expected nonempty mono 16-bit PCM WAV: {path}")
        data = reader.readframes(info.frames)
        if len(data) != info.frames * info.sample_width_bytes:
            raise ValueError(f"Truncated WAV: {path}")
    return info, np.frombuffer(data, dtype="<i2").astype(np.float64) / 32768.0


def _rms(samples: NDArray[np.float64]) -> float:
    return float(np.sqrt(np.mean(np.square(samples))))


def _db(amplitude: float) -> float | None:
    # JSON has no negative infinity. An exact zero has its own explicit flag.
    return 20 * math.log10(amplitude) if amplitude > 0 else None


def _residual(reference: NDArray[np.float64], candidate: NDArray[np.float64]) -> dict[str, Any]:
    if (
        reference.shape != candidate.shape
        or not reference.size
        or not np.all(np.isfinite(reference))
        or not np.all(np.isfinite(candidate))
    ):
        raise ValueError("Null requires finite, equal-length, nonempty signals")
    ref_rms = _rms(reference)
    if ref_rms == 0:
        raise ValueError("Null requires non-silent reference")
    delta = candidate - reference
    residual_rms = _rms(delta)
    return {
        "rms_dbfs": _db(residual_rms),
        "peak_dbfs": _db(float(np.max(np.abs(delta)))),
        "rms_relative_reference_db": _db(residual_rms / ref_rms),
        "exact_zero": residual_rms == 0,
    }


def null_report(
    raw: NDArray[np.float64], processed: NDArray[np.float64], gain_db: float
) -> dict[str, Any]:
    if not math.isfinite(gain_db):
        raise ValueError("Staging gain must be finite")
    scalar = 10 ** (gain_db / 20)
    staged = processed * scalar
    compensated = _residual(raw * scalar, staged)
    return {
        "pre_staging": _residual(raw, processed),
        "staged_vs_unstaged_raw": _residual(raw, staged),
        "staged_vs_same_gain_raw": compensated,
        "simulated_staging_peak_dbfs": _db(float(np.max(np.abs(staged)))),
        "below_proposed_relative_db": compensated["exact_zero"]
        or compensated["rms_relative_reference_db"] < PROPOSED_NULL_DB,
    }


def _load_manifest(manifest: Path, defaults: dict[str, Any]) -> tuple[str, list[ClipInput]]:
    payload = load_json_object(manifest)
    if payload is None or set(payload) != {"provenance", "clean", "noisy"}:
        raise ValueError("Manifest must contain exactly provenance, clean and noisy")
    provenance = payload["provenance"]
    if not isinstance(provenance, str) or not provenance.strip():
        raise ValueError("Provide nonempty input provenance")
    clips: list[ClipInput] = []
    seen_ids: set[str] = set()
    seen_paths: set[Path] = set()
    presets = resolve_presets(defaults)
    for kind in ("clean", "noisy"):
        rows = payload[kind]
        if not isinstance(rows, list) or not rows:
            raise ValueError(f"Provide at least one {kind} clip")
        for row in rows:
            if not isinstance(row, dict) or set(row) != {"id", "path", "presets"}:
                raise ValueError("Each clip must contain exactly id, path and presets")
            clip_id, path_text, names = row["id"], row["path"], row["presets"]
            if not isinstance(clip_id, str) or not clip_id.strip() or clip_id in seen_ids:
                raise ValueError("Clip ids must be nonempty and unique")
            if not isinstance(path_text, str) or not path_text.strip():
                raise ValueError("Clip path must be nonempty")
            path = (manifest.parent / path_text).resolve()
            if path.suffix.lower() != ".wav" or not path.is_file() or path in seen_paths:
                raise ValueError(f"Clip must be a unique existing WAV: {path}")
            if (
                not isinstance(names, list)
                or any(
                    not isinstance(n, str) or n not in CLEANUP_PRESETS or n not in presets
                    for n in names
                )
                or len(names) != len(set(names))
                or (kind == "clean" and names)
            ):
                raise ValueError("Select unique existing noise/gate presets only for noisy clips")
            seen_ids.add(clip_id)
            seen_paths.add(path)
            clips.append(ClipInput(clip_id, path, kind, tuple(names)))
    return provenance, clips


def _render_pair(
    clip: ClipInput, workspace: Path, defaults: dict[str, Any]
) -> tuple[Path, Path, dict[str, Any]]:
    info, source_samples = read_pcm(clip.path)
    if _rms(source_samples) == 0:
        raise ValueError(f"Silent clip: {clip.id}")
    if np.any(np.abs(source_samples) >= 32767 / 32768):
        raise ValueError(f"Input PCM reaches full scale: {clip.id}")
    project = EpisodeProject.create("Cleanup proof", str(workspace))
    project.ensure_dirs()
    source = project.raw_dir() / "input.wav"
    shutil.copyfile(clip.path, source)
    track = Track(
        id="dialogue",
        label="Dialogue",
        media=MediaAsset(
            path=str(source.relative_to(workspace)),
            duration_sec=info.frames / info.sample_rate,
            sample_rate=info.sample_rate,
            channels=info.channels,
        ),
    )
    project.tracks.append(track)
    ensure_dialogue_clips(project)
    eng = FFmpegEngine()
    raw = workspace / "raw.wav"
    processed = workspace / "processed.wav"
    eng.render_dialogue_track(project, track, raw, defaults)
    for preset in clip.presets:
        apply_preset_to_chain(project, track.id, preset, defaults=defaults)
    clean_audio(project, defaults)
    compress_tracks(project, defaults)
    balance_summary = balance_tracks(project, defaults)
    track = project.tracks[0]
    if track.balance_basis is None:
        raise ValueError(
            f"Production level staging did not measure clip {clip.id}: {balance_summary}"
        )
    eng.render_dialogue_track(project, track, processed, defaults)
    raw_info, raw_samples = read_pcm(raw)
    processed_info, processed_samples = read_pcm(processed)
    if raw_info != processed_info or raw_info != info:
        raise ValueError(f"Rendered format or frames differ from input: {clip.id}")
    if not np.array_equal(raw_samples, source_samples):
        raise ValueError(f"Empty-chain render changed the source samples: {clip.id}")
    if np.any(np.abs(processed_samples) >= 32767 / 32768):
        raise ValueError(f"Processed PCM reaches full scale: {clip.id}")
    if _rms(processed_samples) == 0:
        raise ValueError(f"Processed render is silent: {clip.id}")
    return (
        raw,
        processed,
        {
            "id": clip.id,
            "input_sha256": sha256_file(source),
            "format": asdict(info),
            "presets": list(clip.presets),
            "effects": [
                effect.model_dump(mode="json")
                for chain in project.processing_chains
                if chain.track_id == track.id
                for effect in chain.effects
            ],
            "gain_db": track.gain_db,
            "balance_measured_lufs": track.balance_basis.measured_lufs,
            "balance_speech_gated": track.balance_basis.speech_gated,
            "null": null_report(raw_samples, processed_samples, track.gain_db),
        },
    )


def build(manifest: Path, output: Path, seed: int) -> dict[str, Any]:
    defaults = bundled_defaults()
    provenance, clips = _load_manifest(manifest, defaults)
    output = output.resolve()
    if output.exists() or any(output.is_relative_to(clip.path.parent) for clip in clips):
        raise ValueError("Output must be a new directory outside every input audio directory")
    hashes = [sha256_file(clip.path) for clip in clips]
    if len(hashes) != len(set(hashes)):
        raise ValueError("Different clips must not contain identical WAV files")
    expected_hashes = dict(zip((clip.path for clip in clips), hashes, strict=True))
    ffmpeg_version = list(resolve_ffmpeg_pair().version)
    fingerprint = json.dumps(
        {
            "seed": seed,
            "clips": [
                (digest, clip.kind, clip.presets)
                for digest, clip in zip(hashes, clips, strict=True)
            ],
            "defaults": defaults,
            "ffmpeg_version": ffmpeg_version,
        },
        sort_keys=True,
    )
    pack_id = short_digest(fingerprint)
    rng = random.Random(seed)
    noisy = [clip for clip in clips if clip.kind == "noisy"]
    rng.shuffle(noisy)
    order = [clip for clip in clips if clip.kind == "clean"] + noisy
    clean_reports: list[dict[str, Any]] = []
    pairs: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="cleanup-scorecard-") as temp:
        scratch = Path(temp)
        bundle = scratch / "bundle"
        listen = bundle / "listen"
        listen.mkdir(parents=True)
        for index, clip in enumerate(order):
            raw, processed, report = _render_pair(clip, scratch / f"clip-{index}", defaults)
            if report["input_sha256"] != expected_hashes[clip.path]:
                raise ValueError(f"Input changed during render: {clip.id}")
            if clip.kind == "clean":
                clean_reports.append(report)
                continue
            raw_hash, processed_hash = sha256_file(raw), sha256_file(processed)
            pair_hash = short_digest("".join(sorted((raw_hash, processed_hash))))
            pair_id = f"pair_{pack_id}_{pair_hash}_{len(pairs):03d}"
            processed_side = rng.choice((1, 2))
            pair_dir = listen / pair_id
            pair_dir.mkdir()
            shutil.copyfile(processed, pair_dir / f"{processed_side}.wav")
            shutil.copyfile(raw, pair_dir / f"{3 - processed_side}.wav")
            pairs.append(
                {
                    "pair_id": pair_id,
                    "processed_side": processed_side,
                    "raw_sha256": raw_hash,
                    "processed_sha256": processed_hash,
                    **report,
                }
            )
        with (listen / "answers.csv").open("w", encoding="utf-8", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=ANSWER_FIELDS)
            writer.writeheader()
            writer.writerows({"pair_id": pair["pair_id"]} for pair in pairs)
        write_json_atomic(listen / "manifest.json", {"pair_ids": [p["pair_id"] for p in pairs]})
        key = {
            "provenance": provenance,
            "pack_id": pack_id,
            "seed": seed,
            "ffmpeg_version": ffmpeg_version,
            "clean": clean_reports,
            "pairs": pairs,
            "proposed_null_relative_db": PROPOSED_NULL_DB,
            "proposed_listening_count": PROPOSED_LISTENING_COUNT,
            "proposed_preferred_count": PROPOSED_PREFERRED_COUNT,
            "listening_mode": "pre-staging PCM, no added level matching",
        }
        write_json_atomic(bundle / "key.json", key)
        if any(sha256_file(path) != digest for path, digest in expected_hashes.items()):
            raise ValueError("Input changed during proof")
        shutil.copytree(bundle, output)
    return {"clean": clean_reports, "noisy_pairs": len(pairs), "listening_scored": False}


def score(key_path: Path, answers: Path) -> dict[str, Any]:
    key = load_json_object(key_path)
    if key is None or not isinstance(key.get("pairs"), list) or not key["pairs"]:
        raise ValueError("Missing nonempty owner key pairs")
    roles: dict[str, int] = {}
    for pair in key["pairs"]:
        if (
            not isinstance(pair, dict)
            or not isinstance(pair.get("pair_id"), str)
            or not pair["pair_id"]
            or pair["pair_id"] in roles
            or type(pair.get("processed_side")) is not int
            or pair["processed_side"] not in (1, 2)
        ):
            raise ValueError("Invalid owner key pair")
        roles[pair["pair_id"]] = pair["processed_side"]
    preferred = raw_preferred = ties = 0
    processed_artifacts = dict.fromkeys(ARTIFACTS, 0)
    raw_artifacts = dict.fromkeys(ARTIFACTS, 0)
    seen: set[str] = set()
    answered: set[str] = set()
    with answers.open(encoding="utf-8", newline="") as file:
        reader = csv.DictReader(file)
        if reader.fieldnames != list(ANSWER_FIELDS):
            raise ValueError("Unexpected answer CSV columns")
        for row in reader:
            if None in row or any(value is None for value in row.values()):
                raise ValueError("Malformed answer row")
            pair_id = row["pair_id"]
            if pair_id not in roles or pair_id in seen:
                raise ValueError(f"Unknown or duplicate pair: {pair_id}")
            seen.add(pair_id)
            if all(not row[field] for field in ANSWER_FIELDS[1:]):
                continue
            prefer = row["prefer"]
            if prefer not in {"1", "2", "tie"} or any(
                row[field] not in {"yes", "no"} for field in ANSWER_FIELDS[2:]
            ):
                raise ValueError(f"Invalid or partially filled answer: {pair_id}")
            answered.add(pair_id)
            side = roles[pair_id]
            preferred += prefer == str(side)
            raw_preferred += prefer == str(3 - side)
            ties += prefer == "tie"
            for kind in ARTIFACTS:
                processed_artifacts[kind] += row[f"{kind}_{side}"] == "yes"
                raw_artifacts[kind] += row[f"{kind}_{3 - side}"] == "yes"
    complete = len(answered) == len(roles)
    proposed_set_size = len(roles) == PROPOSED_LISTENING_COUNT
    return {
        "pairs": len(roles),
        "answered": len(answered),
        "missing": sorted(roles.keys() - answered),
        "complete": complete,
        "processed_preferred": preferred,
        "raw_preferred": raw_preferred,
        "ties": ties,
        "processed_artifact_counts": processed_artifacts,
        "raw_artifact_counts": raw_artifacts,
        "proposed_set_size": proposed_set_size,
        "meets_proposed_listening_counts": (
            preferred >= PROPOSED_PREFERRED_COUNT and not any(processed_artifacts.values())
            if complete and proposed_set_size
            else None
        ),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    builder = sub.add_parser("build")
    builder.add_argument("--manifest", type=Path, required=True)
    builder.add_argument("--output", type=Path, required=True)
    builder.add_argument("--seed", type=int, required=True)
    scorer = sub.add_parser("score")
    scorer.add_argument("--key", type=Path, required=True)
    scorer.add_argument("--answers", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        report = (
            build(args.manifest.resolve(), args.output, args.seed)
            if args.command == "build"
            else score(args.key, args.answers)
        )
    except Exception as exc:
        print(f"Cleanup proof incomplete: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2, allow_nan=False))
    return int(args.command == "score" and not (report["complete"] and report["proposed_set_size"]))


if __name__ == "__main__":
    raise SystemExit(main())
