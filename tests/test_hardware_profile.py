"""The hardware probe (#2247): fake profiles per platform, never-raising, honest fallbacks."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from zipfile import ZipFile

import pytest

from podcast_mcp.util import hardware, host_platform
from podcast_mcp.util.hardware import (
    COREML_PROVIDER,
    CPU_PROVIDER,
    CUDA_PROVIDER,
    DIRECTML_PROVIDER,
    CudaDevice,
    HardwareProfile,
    accelerator_preference,
    cgroup_cpu_limit,
    cpu_only_profile,
    effective_cpu_count,
    hardware_profile,
    probe_hardware,
    use_hardware_profile,
)


def _profile(**kw) -> HardwareProfile:
    base = cpu_only_profile(8)
    fields = {**base.__dict__, **kw}
    return HardwareProfile(**fields)


NVIDIA = _profile(
    system="Linux",
    cuda=CudaDevice("RTX 4070", 12282, "555.42"),
    onnx_providers=(CUDA_PROVIDER, CPU_PROVIDER),
    ctranslate2_cuda_devices=1,
)
APPLE = _profile(
    system="Darwin",
    machine="arm64",
    apple_silicon=True,
    onnx_providers=(COREML_PROVIDER, CPU_PROVIDER),
)
WINDOWS = _profile(
    system="Windows", directml=True, onnx_providers=(DIRECTML_PROVIDER, CPU_PROVIDER)
)


@pytest.mark.parametrize(
    ("profile", "order", "words"),
    [
        (NVIDIA, (CUDA_PROVIDER, CPU_PROVIDER), "NVIDIA GPU (RTX 4070)"),
        (APPLE, (COREML_PROVIDER, CPU_PROVIDER), "Apple Silicon"),
        (WINDOWS, (DIRECTML_PROVIDER, CPU_PROVIDER), "DirectML"),
        (cpu_only_profile(8), (CPU_PROVIDER,), "No GPU found"),
    ],
)
def test_provider_order_and_summary_per_platform(profile, order, words) -> None:
    assert profile.onnx_provider_order("auto") == order
    assert words in profile.summary("auto")


def test_cuda_outranks_coreml_and_directml_and_cpu_is_always_last() -> None:
    mixed = _profile(
        onnx_providers=(DIRECTML_PROVIDER, COREML_PROVIDER, CUDA_PROVIDER),
        cuda=CudaDevice("RTX 4070", 12000, "550.1"),
        apple_silicon=True,
        directml=True,
    )
    assert mixed.onnx_provider_order() == (
        CUDA_PROVIDER,
        COREML_PROVIDER,
        DIRECTML_PROVIDER,
        CPU_PROVIDER,
    )


@pytest.mark.parametrize("profile", [NVIDIA, APPLE, WINDOWS])
def test_cpu_preference_leaves_only_the_cpu_provider(profile) -> None:
    assert profile.onnx_provider_order("cpu") == (CPU_PROVIDER,)
    assert "turned off" in profile.summary("cpu")


def test_summary_counts_cores_in_plain_words() -> None:
    capped = _profile(logical_cores=8, effective_cores=2)
    assert "2 usable CPU cores of 8" in capped.summary()
    assert "1 usable CPU core." in _profile(effective_cores=1, logical_cores=1).summary()


def test_to_dict_is_json_ready_and_carries_the_decision() -> None:
    out = NVIDIA.to_dict("auto")
    assert out["onnx_provider_order"] == [CUDA_PROVIDER, CPU_PROVIDER]
    assert out["preference"] == "auto"
    assert out["cuda"]["name"] == "RTX 4070"
    assert out["summary"].startswith("NVIDIA GPU")


def test_preference_env_beats_config_and_junk_falls_back_to_auto(monkeypatch) -> None:
    monkeypatch.delenv("PODCAST_ACCELERATOR", raising=False)
    assert accelerator_preference(None) == "auto"
    assert accelerator_preference({"performance": {"accelerator": "cpu"}}) == "cpu"
    assert accelerator_preference({"performance": {"accelerator": "tpu"}}) == "auto"
    assert accelerator_preference({"performance": None}) == "auto"
    monkeypatch.setenv("PODCAST_ACCELERATOR", " CPU ")
    assert accelerator_preference({"performance": {"accelerator": "auto"}}) == "cpu"
    monkeypatch.setenv("PODCAST_ACCELERATOR", "gpu")
    assert accelerator_preference({"performance": {"accelerator": "cpu"}}) == "cpu"


def test_cgroup_v2_and_v1_quota_in_cores(tmp_path: Path) -> None:
    (tmp_path / "cpu.max").write_text("150000 100000\n")
    assert cgroup_cpu_limit(tmp_path) == 1.5
    (tmp_path / "cpu.max").write_text("max 100000\n")
    assert cgroup_cpu_limit(tmp_path) is None
    v1 = tmp_path / "v1"
    (v1 / "cpu").mkdir(parents=True)
    (v1 / "cpu" / "cpu.cfs_quota_us").write_text("200000\n")
    (v1 / "cpu" / "cpu.cfs_period_us").write_text("100000\n")
    assert cgroup_cpu_limit(v1) == 2.0
    (v1 / "cpu" / "cpu.cfs_quota_us").write_text("-1\n")
    assert cgroup_cpu_limit(v1) is None
    assert cgroup_cpu_limit(tmp_path / "missing") is None


def test_effective_cores_take_the_smallest_of_logical_affinity_and_quota(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(hardware.os, "process_cpu_count", lambda: 6, raising=False)
    assert effective_cpu_count(8, tmp_path) == 6
    (tmp_path / "cpu.max").write_text("250000 100000\n")
    assert effective_cpu_count(8, tmp_path) == 3
    (tmp_path / "cpu.max").write_text("10000 100000\n")
    assert effective_cpu_count(8, tmp_path) == 1


def test_effective_cores_use_affinity_when_process_cpu_count_is_missing(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.delattr(hardware.os, "process_cpu_count", raising=False)
    monkeypatch.setattr(hardware.os, "sched_getaffinity", lambda _pid: {0, 1}, raising=False)
    assert effective_cpu_count(8, tmp_path) == 2


def test_linux_physical_cores_count_distinct_core_ids(tmp_path: Path) -> None:
    info = tmp_path / "cpuinfo"
    info.write_text(
        "processor : 0\nphysical id : 0\ncore id : 0\n\n"
        "processor : 1\nphysical id : 0\ncore id : 0\n\n"
        "processor : 2\nphysical id : 0\ncore id : 1\n\n"
        "processor : 3\nphysical id : 1\ncore id : 0\n"
    )
    assert hardware._linux_physical_cores(info) == 3


def test_nvidia_smi_parses_name_vram_and_driver(monkeypatch) -> None:
    monkeypatch.setattr(hardware.shutil, "which", lambda _name: "/usr/bin/nvidia-smi")

    def run(cmd, **_kw):
        return subprocess.CompletedProcess(cmd, 0, "NVIDIA RTX A4000, 16376, 550.54\n", "")

    assert hardware._nvidia_smi(run) == CudaDevice("NVIDIA RTX A4000", 16376, "550.54")


@pytest.mark.parametrize("failure", [OSError("gone"), subprocess.TimeoutExpired("x", 3)])
def test_nvidia_smi_failures_read_as_no_detail(monkeypatch, failure) -> None:
    monkeypatch.setattr(hardware.shutil, "which", lambda _name: "/usr/bin/nvidia-smi")

    def run(*_a, **_kw):
        raise failure

    assert hardware._nvidia_smi(run) is None


def test_nvidia_smi_missing_binary_is_no_detail(monkeypatch) -> None:
    monkeypatch.setattr(hardware.shutil, "which", lambda _name: None)
    assert hardware._nvidia_smi() is None


def test_probe_reads_the_providers_and_cuda_count(monkeypatch) -> None:
    monkeypatch.setattr(hardware, "_onnx_providers", lambda: (CUDA_PROVIDER, CPU_PROVIDER))
    monkeypatch.setattr(hardware, "_ctranslate2_cuda_devices", lambda: 2)
    monkeypatch.setattr(hardware, "_nvidia_smi", lambda: CudaDevice("Quadro", 8000, "540.1"))
    profile = probe_hardware()
    assert profile.cuda == CudaDevice("Quadro", 8000, "540.1")
    assert profile.ctranslate2_cuda_devices == 2
    assert profile.onnx_provider_order()[0] == CUDA_PROVIDER
    assert 1 <= profile.effective_cores <= profile.logical_cores


def test_cuda_count_without_nvidia_smi_still_reports_a_device(monkeypatch) -> None:
    monkeypatch.setattr(hardware, "_onnx_providers", lambda: (CUDA_PROVIDER, CPU_PROVIDER))
    monkeypatch.setattr(hardware, "_ctranslate2_cuda_devices", lambda: 1)
    monkeypatch.setattr(hardware, "_nvidia_smi", lambda: None)
    assert probe_hardware().cuda == CudaDevice()


def test_a_listed_provider_without_a_device_is_not_a_gpu(monkeypatch) -> None:
    monkeypatch.setattr(hardware, "_onnx_providers", lambda: (CUDA_PROVIDER, CPU_PROVIDER))
    monkeypatch.setattr(hardware, "_ctranslate2_cuda_devices", lambda: 0)
    monkeypatch.setattr(hardware, "_nvidia_smi", lambda: None)
    profile = probe_hardware()
    assert profile.cuda is None
    assert profile.onnx_provider_order() == (CPU_PROVIDER,)
    assert "No GPU found" in profile.summary()


def test_coreml_on_an_intel_mac_is_not_used() -> None:
    intel = _profile(
        system="Darwin", machine="x86_64", onnx_providers=(COREML_PROVIDER, CPU_PROVIDER)
    )
    assert intel.onnx_provider_order() == (CPU_PROVIDER,)


def test_one_failing_part_keeps_the_others(monkeypatch) -> None:
    def broken():
        raise OSError("libcudart.so missing")

    monkeypatch.setattr(hardware, "_onnx_providers", broken)
    monkeypatch.setattr(hardware, "_ctranslate2_cuda_devices", lambda: 0)
    monkeypatch.setattr(hardware, "_nvidia_smi", lambda: None)
    monkeypatch.setattr(hardware, "_ram_bytes", lambda: 123)
    monkeypatch.setattr(hardware, "_physical_cores", lambda: 3)
    profile = probe_hardware()
    assert profile.onnx_providers == (CPU_PROVIDER,)
    assert profile.ram_bytes == 123
    assert profile.physical_cores == 3


def test_a_failing_probe_reads_as_cpu_only_and_never_raises(monkeypatch) -> None:
    def boom():
        raise RuntimeError("driver exploded")

    monkeypatch.setattr(hardware, "_onnx_providers", boom)
    monkeypatch.setattr(hardware, "_ctranslate2_cuda_devices", lambda: 0)
    monkeypatch.setattr(hardware, "_nvidia_smi", lambda: None)
    profile = probe_hardware()
    assert profile.onnx_provider_order() == (CPU_PROVIDER,)
    assert profile.cuda is None
    assert profile.effective_cores >= 1


def test_missing_onnxruntime_is_cpu_only(monkeypatch) -> None:
    import builtins

    real = builtins.__import__

    def deny(name, *args, **kw):
        if name == "onnxruntime":
            raise ImportError(name)
        return real(name, *args, **kw)

    monkeypatch.setattr(builtins, "__import__", deny)
    assert hardware._onnx_providers() == (CPU_PROVIDER,)


def test_the_profile_is_computed_once_and_a_fake_can_replace_it(monkeypatch) -> None:
    calls: list[int] = []
    monkeypatch.setattr(hardware, "probe_hardware", lambda: calls.append(1) or cpu_only_profile(2))
    hardware.reset_hardware_cache()
    try:
        first = hardware_profile()
        assert hardware_profile() is first
        assert calls == [1]
        with use_hardware_profile(NVIDIA):
            assert hardware_profile() is NVIDIA
        assert hardware_profile() is first
    finally:
        hardware.reset_hardware_cache()


@pytest.mark.parametrize(
    ("preference", "providers", "doctor_prefix"),
    [
        (None, [COREML_PROVIDER, CPU_PROVIDER], "hardware: Apple Silicon"),
        ("cpu", [CPU_PROVIDER], "hardware: Accelerator turned off"),
    ],
)
def test_doctor_and_support_bundle_report_the_profile_in_plain_words(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, preference, providers, doctor_prefix
) -> None:
    from podcast_mcp.services.support import DiagnosticsService

    if preference is None:
        monkeypatch.delenv("PODCAST_ACCELERATOR", raising=False)
    else:
        monkeypatch.setenv("PODCAST_ACCELERATOR", preference)
    with use_hardware_profile(APPLE):
        bundle = DiagnosticsService().build_bundle(None, out_dir=tmp_path, include_logs=False)
    with ZipFile(bundle.path) as archive:
        report = json.loads(archive.read("report.json"))

    checks = [check["message"] for check in report["doctor"]["checks"]]
    assert any(message.startswith(doctor_prefix) for message in checks)
    assert report["hardware"]["onnx_provider_order"] == providers
    assert report["hardware"]["preference"] == (preference or "auto")


def test_preference_reads_the_pipeline_defaults_when_none_are_passed(monkeypatch) -> None:
    from podcast_mcp.config import defaults

    monkeypatch.delenv("PODCAST_ACCELERATOR", raising=False)
    monkeypatch.setattr(defaults, "load_defaults", lambda: {"performance": {"accelerator": "cpu"}})
    assert accelerator_preference() == "cpu"


def test_the_summary_says_speech_to_text_uses_the_nvidia_gpu() -> None:
    assert "speech-to-text uses it when the model fits" in NVIDIA.summary()
    onnx_cpu_only = _profile(cuda=NVIDIA.cuda, ctranslate2_cuda_devices=1)
    assert "speech-to-text uses it" in onnx_cpu_only.summary()


def test_a_gpu_that_onnx_runtime_cannot_use_is_named_in_the_summary() -> None:
    nvidia = _profile(cuda=CudaDevice("RTX 4070", 12000, "550.1"), onnx_providers=(CPU_PROVIDER,))
    assert "NVIDIA GPU found, but ONNX Runtime has no CUDA support" in nvidia.summary()
    apple = _profile(system="Darwin", machine="arm64", apple_silicon=True)
    assert "Apple Silicon found, but ONNX Runtime has no Core ML support" in apple.summary()


MEMINFO = "MemAvailable:    8000000 kB\n"
HOST_AVAILABLE = 8_000_000 * 1024


def _linux_ram(monkeypatch, host, tmp_path: Path, cgroup: dict[str, str] | None = None) -> None:
    meminfo = tmp_path / "meminfo"
    meminfo.write_text(MEMINFO)
    root = tmp_path / "cgroup"
    for name, text in (cgroup or {}).items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    host(host_platform.LINUX, real_syscalls=False)
    monkeypatch.setattr(hardware, "_MEMINFO", meminfo)
    monkeypatch.setattr(hardware, "_CGROUP_ROOT", root)
    monkeypatch.setattr(hardware, "_SELF_CGROUP", tmp_path / "no_self_cgroup")


def test_linux_available_ram_reads_memavailable_without_a_cgroup(
    monkeypatch, host, tmp_path
) -> None:
    _linux_ram(monkeypatch, host, tmp_path)
    assert hardware.available_ram_bytes() == HOST_AVAILABLE


def test_linux_available_ram_is_capped_by_the_cgroup_v2_limit(monkeypatch, host, tmp_path) -> None:
    _linux_ram(
        monkeypatch,
        host,
        tmp_path,
        {"memory.max": "4000000000\n", "memory.current": "1000000000\n"},
    )
    assert hardware.available_ram_bytes() == 3_000_000_000


def _self_cgroup(monkeypatch, tmp_path: Path, line: str) -> None:
    path = tmp_path / "self_cgroup"
    path.write_text(line)
    monkeypatch.setattr(hardware, "_SELF_CGROUP", path)


def test_linux_available_ram_is_capped_by_a_nested_cgroup_below_an_unlimited_root(
    monkeypatch, host, tmp_path
) -> None:
    _linux_ram(
        monkeypatch,
        host,
        tmp_path,
        {
            "memory.max": "max\n",
            "memory.current": "9000000000\n",
            "work/memory.max": "8000000000\n",
            "work/memory.current": "1000000000\n",
            "work/job/memory.max": "4000000000\n",
            "work/job/memory.current": "3500000000\n",
        },
    )
    _self_cgroup(monkeypatch, tmp_path, "0::/work/job\n")
    assert hardware.available_ram_bytes() == 500_000_000


def test_linux_available_ram_is_capped_by_a_tighter_parent_of_an_unlimited_leaf(
    monkeypatch, host, tmp_path
) -> None:
    _linux_ram(
        monkeypatch,
        host,
        tmp_path,
        {
            "work/memory.max": "2000000000\n",
            "work/memory.current": "1000000000\n",
            "work/job/memory.max": "max\n",
            "work/job/memory.current": "100000000\n",
        },
    )
    _self_cgroup(monkeypatch, tmp_path, "0::/work/job\n")
    assert hardware.available_ram_bytes() == 1_000_000_000


@pytest.mark.parametrize("line", ["", "garbage\n", "1:memory:/work\n", "0::/../escape\n"])
def test_linux_available_ram_falls_back_to_the_root_when_the_own_cgroup_is_unreadable(
    monkeypatch, host, tmp_path, line
) -> None:
    _linux_ram(
        monkeypatch,
        host,
        tmp_path,
        {"memory.max": "4000000000\n", "memory.current": "1000000000\n"},
    )
    _self_cgroup(monkeypatch, tmp_path, line)
    assert hardware.available_ram_bytes() == 3_000_000_000


def test_linux_available_ram_uses_the_tightest_limit_when_the_leaf_is_looser(
    monkeypatch, host, tmp_path
) -> None:
    _linux_ram(
        monkeypatch,
        host,
        tmp_path,
        {
            "work/memory.max": "1500000000\n",
            "work/memory.current": "1400000000\n",
            "work/job/memory.max": "4000000000\n",
            "work/job/memory.current": "1000000000\n",
        },
    )
    _self_cgroup(monkeypatch, tmp_path, "0::/work/job\n")
    assert hardware.available_ram_bytes() == 100_000_000


def test_linux_available_ram_falls_back_to_the_root_when_the_own_cgroup_file_is_missing(
    monkeypatch, host, tmp_path
) -> None:
    _linux_ram(
        monkeypatch,
        host,
        tmp_path,
        {"memory.max": "4000000000\n", "memory.current": "1000000000\n"},
    )
    assert not hardware._SELF_CGROUP.exists()
    assert hardware.available_ram_bytes() == 3_000_000_000


def test_linux_available_ram_falls_back_to_the_root_when_the_own_cgroup_is_not_ascii(
    monkeypatch, host, tmp_path
) -> None:
    _linux_ram(
        monkeypatch,
        host,
        tmp_path,
        {"memory.max": "4000000000\n", "memory.current": "1000000000\n"},
    )
    hardware._SELF_CGROUP.write_bytes(b"0::/caf\xc3\xa9\n")
    assert hardware.available_ram_bytes() == 3_000_000_000


def test_macos_physical_cores_go_through_the_process_runner(monkeypatch, host) -> None:
    calls: list[list[str]] = []

    def run(cmd, **_kw):
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, "10\n", "")

    host(host_platform.MACOS, real_syscalls=False)
    monkeypatch.setattr(hardware.process, "run", run)
    assert hardware._physical_cores() == 10
    assert calls == [["sysctl", "-n", "hw.physicalcpu"]]


def test_nvidia_smi_defaults_to_the_process_runner(monkeypatch) -> None:
    monkeypatch.setattr(hardware.shutil, "which", lambda _name: "/usr/bin/nvidia-smi")
    monkeypatch.setattr(
        hardware.process,
        "run",
        lambda cmd, **_kw: subprocess.CompletedProcess(cmd, 0, "RTX, 8000, 540.1\n", ""),
    )
    assert hardware._nvidia_smi() == CudaDevice("RTX", 8000, "540.1")


def test_linux_available_ram_is_capped_by_the_cgroup_v1_limit(monkeypatch, host, tmp_path) -> None:
    _linux_ram(
        monkeypatch,
        host,
        tmp_path,
        {
            "memory/memory.limit_in_bytes": "2000000000\n",
            "memory/memory.usage_in_bytes": "500000000\n",
        },
    )
    assert hardware.available_ram_bytes() == 1_500_000_000


@pytest.mark.parametrize("controllers", ["memory", "cpu,memory", "memory,cpuacct"])
@pytest.mark.parametrize(
    ("leaf_limit", "leaf_used", "parent_limit", "parent_used", "expected"),
    [
        ("4000000000", "3500000000", "9223372036854771712", "0", 500_000_000),
        ("9223372036854771712", "0", "1500000000", "1400000000", 100_000_000),
        ("4000000000", "1000000000", "1500000000", "1400000000", 100_000_000),
        ("1000", "2000", "9223372036854771712", "0", 0),
        ("0", "0", "9223372036854771712", "0", 0),
    ],
)
def test_linux_available_ram_respects_nested_v1_memory_membership(
    monkeypatch,
    host,
    tmp_path,
    controllers,
    leaf_limit,
    leaf_used,
    parent_limit,
    parent_used,
    expected,
) -> None:
    _linux_ram(
        monkeypatch,
        host,
        tmp_path,
        {
            "memory/memory.limit_in_bytes": "9223372036854771712",
            "memory/memory.usage_in_bytes": "0",
            "memory/work/memory.limit_in_bytes": parent_limit,
            "memory/work/memory.usage_in_bytes": parent_used,
            "memory/work/job/memory.limit_in_bytes": leaf_limit,
            "memory/work/job/memory.usage_in_bytes": leaf_used,
        },
    )
    _self_cgroup(monkeypatch, tmp_path, f"7:{controllers}:/work/job\n")
    assert hardware.available_ram_bytes() == expected


@pytest.mark.parametrize("v2_directory", ["", "unified/"])
@pytest.mark.parametrize("v2_leaf_limit", ["1000000000", "max"])
@pytest.mark.parametrize("v1_room", [0, 100_000_000, 900_000_000])
def test_linux_available_ram_uses_the_minimum_across_hybrid_memory_layouts(
    monkeypatch, host, tmp_path, v2_directory, v2_leaf_limit, v1_room
) -> None:
    _linux_ram(
        monkeypatch,
        host,
        tmp_path,
        {
            f"{v2_directory}work/memory.max": "1000000000",
            f"{v2_directory}work/memory.current": "500000000",
            f"{v2_directory}work/job/memory.max": v2_leaf_limit,
            f"{v2_directory}work/job/memory.current": "500000000",
            "memory/work/job/memory.limit_in_bytes": str(1_000_000_000 + v1_room),
            "memory/work/job/memory.usage_in_bytes": "1000000000",
        },
    )
    _self_cgroup(monkeypatch, tmp_path, "0::/work/job\n7:cpu,memory:/work/job\n")
    assert hardware.available_ram_bytes() == min(500_000_000, v1_room)


@pytest.mark.parametrize("leaf_limit", ["9223372036854771712", "junk", None])
def test_linux_available_ram_keeps_a_valid_v1_parent_when_the_leaf_has_no_limit(
    monkeypatch, host, tmp_path, leaf_limit
) -> None:
    files = {
        "memory/work/memory.limit_in_bytes": "2000000000",
        "memory/work/memory.usage_in_bytes": "1000000000",
        "memory/work/job/memory.usage_in_bytes": "1",
    }
    if leaf_limit is not None:
        files["memory/work/job/memory.limit_in_bytes"] = leaf_limit
    _linux_ram(monkeypatch, host, tmp_path, files)
    _self_cgroup(monkeypatch, tmp_path, "7:memory:/work/job\n")
    assert hardware.available_ram_bytes() == 1_000_000_000


@pytest.mark.parametrize(
    "membership",
    ["7:notmemory:/work/job\n", "7:memory:work/job\n", "7:memory:/../escape\n", "garbage\n"],
)
def test_linux_available_ram_ignores_invalid_v1_membership(
    monkeypatch, host, tmp_path, membership
) -> None:
    _linux_ram(
        monkeypatch,
        host,
        tmp_path,
        {
            "memory/work/job/memory.limit_in_bytes": "1",
            "memory/work/job/memory.usage_in_bytes": "0",
            "memory/memory.limit_in_bytes": "2000000000",
            "memory/memory.usage_in_bytes": "500000000",
        },
    )
    _self_cgroup(monkeypatch, tmp_path, membership)
    assert hardware.available_ram_bytes() == 1_500_000_000


def test_linux_available_ram_keeps_valid_membership_beside_malformed_lines(
    monkeypatch, host, tmp_path
) -> None:
    _linux_ram(
        monkeypatch,
        host,
        tmp_path,
        {
            "memory/work/job:task/memory.limit_in_bytes": "1000",
            "memory/work/job:task/memory.usage_in_bytes": "400",
        },
    )
    _self_cgroup(monkeypatch, tmp_path, "bad\n0::relative\n7:memory:/work/job:task\n")
    assert hardware.available_ram_bytes() == 600


@pytest.mark.parametrize(
    "files",
    [
        {"memory.max": "max\n", "memory.current": "1000\n"},
        {
            "memory/memory.limit_in_bytes": "9223372036854771712\n",
            "memory/memory.usage_in_bytes": "1\n",
        },
        {"memory.max": "junk\n", "memory.current": "1000\n"},
        {"memory.max": "4000000000\n"},
    ],
)
def test_linux_available_ram_ignores_an_unlimited_or_unreadable_cgroup(
    monkeypatch, host, tmp_path, files
) -> None:
    _linux_ram(monkeypatch, host, tmp_path, files)
    assert hardware.available_ram_bytes() == HOST_AVAILABLE


def test_linux_available_ram_keeps_the_host_figure_when_it_is_smaller(
    monkeypatch, host, tmp_path
) -> None:
    _linux_ram(
        monkeypatch, host, tmp_path, {"memory.max": "99000000000\n", "memory.current": "0\n"}
    )
    assert hardware.available_ram_bytes() == HOST_AVAILABLE


def test_linux_available_ram_clamps_a_cgroup_over_its_limit_to_zero(
    monkeypatch, host, tmp_path
) -> None:
    _linux_ram(monkeypatch, host, tmp_path, {"memory.max": "1000\n", "memory.current": "2000\n"})
    assert hardware.available_ram_bytes() == 0


def test_linux_available_ram_credits_reclaimable_cgroup_v2_page_cache(
    monkeypatch, host, tmp_path
) -> None:
    _linux_ram(
        monkeypatch,
        host,
        tmp_path,
        {
            "memory.max": "4000000000\n",
            "memory.current": "3500000000\n",
            "memory.stat": "anon 500000000\nshmem 100000000\ninactive_file 2000000000\nactive_file 500000000\n",
        },
    )
    # 3.5 GB current minus 2.5 GB reclaimable file cache = 1.0 GB effective used -> 3.0 GB headroom
    assert hardware.available_ram_bytes() == 3_000_000_000

    # When reclaimable file cache exceeds memory.current, headroom is capped at the cgroup limit.
    _linux_ram(
        monkeypatch,
        host,
        tmp_path,
        {
            "memory.max": "2000\n",
            "memory.current": "500\n",
            "memory.stat": "inactive_file 900\n",
        },
    )
    assert hardware.available_ram_bytes() == 2000


@pytest.mark.parametrize(
    "stat_body",
    [
        "total_inactive_file 2000000000\ntotal_active_file 500000000\n",
        "inactive_file 2000000000\nactive_file 500000000\n",
        "inactive_file 1000000000\ntotal_inactive_file 2000000000\nactive_file 100000000\ntotal_active_file 500000000\n",
    ],
)
def test_linux_available_ram_credits_reclaimable_cgroup_v1_page_cache(
    monkeypatch, host, tmp_path, stat_body
) -> None:
    _linux_ram(
        monkeypatch,
        host,
        tmp_path,
        {
            "memory/memory.limit_in_bytes": "4000000000\n",
            "memory/memory.usage_in_bytes": "3500000000\n",
            "memory/memory.stat": stat_body,
        },
    )
    assert hardware.available_ram_bytes() == 3_000_000_000


def test_linux_available_ram_ignores_malformed_cgroup_memory_stat(
    monkeypatch, host, tmp_path
) -> None:
    _linux_ram(
        monkeypatch,
        host,
        tmp_path,
        {
            "memory.max": "4000000000\n",
            "memory.current": "3500000000\n",
            "memory.stat": "bad line\ninactive_file nope\nactive_file -5\n",
        },
    )
    assert hardware.available_ram_bytes() == 500_000_000

    # A negative value on one file stat does not reduce a valid positive paired counter.
    _linux_ram(
        monkeypatch,
        host,
        tmp_path,
        {
            "memory.max": "4000000000\n",
            "memory.current": "3500000000\n",
            "memory.stat": "inactive_file 2000000000\nactive_file -500000000\n",
        },
    )
    assert hardware.available_ram_bytes() == 2_500_000_000


def test_linux_available_ram_is_none_without_meminfo(monkeypatch, host, tmp_path) -> None:
    host(host_platform.LINUX, real_syscalls=False)
    monkeypatch.setattr(hardware, "_MEMINFO", tmp_path / "missing")
    assert hardware.available_ram_bytes() is None


VM_STAT = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                               1000.
Pages active:                             5000.
Pages inactive:                           2000.
Pages speculative:                         500.
Pages wired down:                         3000.
"""


def test_macos_available_ram_sums_free_inactive_and_speculative_pages(monkeypatch, host) -> None:
    host(host_platform.MACOS, real_syscalls=False)
    monkeypatch.setattr(
        hardware.process,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=VM_STAT),
    )
    assert hardware.available_ram_bytes() == 3500 * 16384


@pytest.mark.parametrize(
    "failure", [FileNotFoundError("vm_stat"), subprocess.TimeoutExpired("vm_stat", 1)]
)
def test_macos_available_ram_is_none_when_vm_stat_fails(monkeypatch, host, failure) -> None:
    def boom(*a, **k):
        raise failure

    host(host_platform.MACOS, real_syscalls=False)
    monkeypatch.setattr(hardware.process, "run", boom)
    assert hardware.available_ram_bytes() is None


def test_macos_available_ram_is_none_for_unparseable_output(monkeypatch, host) -> None:
    host(host_platform.MACOS, real_syscalls=False)
    monkeypatch.setattr(
        hardware.process,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout="nonsense"),
    )
    assert hardware.available_ram_bytes() is None


def test_windows_available_ram_reads_available_physical_memory(monkeypatch, host) -> None:
    asked: list[str] = []
    host(host_platform.WINDOWS, real_syscalls=False)
    monkeypatch.setattr(hardware, "_ram_bytes_win32", lambda field: asked.append(field) or 123)
    assert hardware.available_ram_bytes() == 123
    assert asked == ["ullAvailPhys"]


def test_ram_bytes_win32_reads_the_named_field_of_the_memory_status(monkeypatch) -> None:
    def fill(ref) -> int:
        ref._obj.ullAvailPhys = 4096
        ref._obj.ullTotalPhys = 8192
        return 1

    kernel32 = type("K", (), {"GlobalMemoryStatusEx": staticmethod(fill)})
    monkeypatch.setattr(
        hardware.ctypes, "windll", type("W", (), {"kernel32": kernel32}), raising=False
    )
    assert hardware._ram_bytes_win32("ullAvailPhys") == 4096
    assert hardware._ram_bytes_win32("ullTotalPhys") == 8192
    monkeypatch.setattr(kernel32, "GlobalMemoryStatusEx", staticmethod(lambda ref: 0))
    assert hardware._ram_bytes_win32("ullAvailPhys") is None
