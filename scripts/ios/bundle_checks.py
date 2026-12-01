"""Checks over a built iOS app that App Store processing or this repository's rules care about.

Each check returns a ``CheckReport``; none contacts Apple. Parsing is separate from reading, so
the rules are tested over plain mappings and small fixture trees.
"""

from __future__ import annotations

import json
import plistlib
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from scripts.ios import trust_roots
from scripts.ios.framework_plists import PLIST_ERRORS, is_stale_temporary
from scripts.ios.framework_plists import check as check_framework_plists
from scripts.ios.release_run import capture

ROOT = Path(__file__).resolve().parents[2]
PRIVACY_CONTRACT = ROOT / "contracts" / "ios-privacy.json"
MINIMUM_OS = "17.0"
BUILD_NUMBER = re.compile(r"^(?:0|[1-9]\d*)(?:\.(?:0|[1-9]\d*)){2}$")
FFMPEG_EMBEDDED = True
FFMPEG_SIZE_BUDGET = 25 * 1024 * 1024
FFMPEG_BINARY = Path("Frameworks") / "FFmpeg.framework" / "FFmpeg"
FFMPEG_PRIVACY_MANIFEST = Path("Frameworks") / "FFmpeg.framework" / "PrivacyInfo.xcprivacy"
FFMPEG_EXPORTS = frozenset(
    {
        "sc_ffmpeg_abi_version",
        "sc_ffmpeg_build_id",
        "sc_ffmpeg_start",
        "sc_ffmpeg_wait",
        "sc_ffmpeg_cancel",
    }
)
WHISPER_EMBEDDED = True
WHISPER_SIZE_BUDGET = 12 * 1024 * 1024
WHISPER_BINARY = Path("Frameworks") / "Whisper.framework" / "Whisper"
WHISPER_PRIVACY_MANIFEST = Path("Frameworks") / "Whisper.framework" / "PrivacyInfo.xcprivacy"
WHISPER_EXPORTS = frozenset(
    {"sc_whisper_abi_version", "sc_whisper_start", "sc_whisper_wait", "sc_whisper_cancel"}
)
NmRunner = Callable[[Path, list[str]], str]
MACHO_MAGICS = (b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"\xfe\xed\xfa\xcf", b"\xbe\xba\xfe\xca")


@dataclass(frozen=True)
class CheckReport:
    name: str
    problems: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    facts: Mapping[str, object] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.problems


@dataclass(frozen=True)
class PlistExpectation:
    bundle_identifier: str
    name: str
    marketing_version: str
    build_number: str


def check_info_plist(plist: Mapping[str, object], expect: PlistExpectation) -> CheckReport:
    wanted = {
        "CFBundleIdentifier": expect.bundle_identifier,
        "CFBundleName": expect.name,
        "CFBundleShortVersionString": expect.marketing_version,
        "CFBundleVersion": expect.build_number,
        "MinimumOSVersion": MINIMUM_OS,
        "ITSAppUsesNonExemptEncryption": False,
    }
    problems = [
        f"{key} is {plist.get(key)!r}, expected {value!r}"
        for key, value in wanted.items()
        if plist.get(key) != value or type(plist.get(key)) is not type(value)
    ]
    if not BUILD_NUMBER.fullmatch(str(plist.get("CFBundleVersion", ""))):
        problems.append("CFBundleVersion is not three dot-separated integers")
    return CheckReport(
        "info plist", tuple(problems), facts={"build_number": plist.get("CFBundleVersion")}
    )


def is_macho(path: Path) -> bool:
    with path.open("rb") as handle:
        return handle.read(4) in MACHO_MAGICS


def check_layout(app: Path) -> CheckReport:
    """No static libraries, no loose shared object, and every Mach-O is the main executable or
    inside a framework, and every nested framework carries a framework Info.plist."""
    problems: list[str] = []
    machos = 0
    for path in sorted(app.rglob("*")):
        relative = path.relative_to(app)
        parts = relative.parts
        in_framework = (
            parts[0] == "Frameworks"
            and len(parts) >= 3
            and parts[1].casefold().endswith(".framework")
        )
        in_storyboard = (
            path.name == "Info.plist"
            and parts[-2:-1] != ()
            and parts[-2].casefold().endswith(".storyboardc")
            and (len(parts) == 2 or (len(parts) == 3 and parts[0].casefold().endswith(".lproj")))
        )
        if path.name.casefold() == "info.plist" and not (
            parts == ("Info.plist",)
            or (in_framework and len(parts) == 3 and path.name == "Info.plist")
            or in_storyboard
        ):
            problems.append(f"unexpected Info.plist {relative.as_posix()}")
        if path.name == "Info.plist" and path.is_symlink():
            problems.append(f"symlinked Info.plist {relative.as_posix()}")
        if is_stale_temporary(path.name) and not path.is_dir():
            problems.append(f"stale temporary file {relative.as_posix()}")
        if path.is_symlink() or not path.is_file():
            continue
        if path.suffix == ".a":
            problems.append(f"static library {relative}")
        elif path.suffix in {".so", ".dylib"} and not in_framework:
            problems.append(f"loose {path.suffix} {relative}")
        elif "__pycache__" in parts:
            problems.append(f"bytecode cache {relative}")
        if is_macho(path):
            machos += 1
            if not in_framework and len(parts) != 1:
                problems.append(f"Mach-O outside the executable and Frameworks: {relative}")
    problems += check_framework_plists(app)
    return CheckReport("bundle layout", tuple(problems), facts={"mach_o_files": machos})


def check_trust_store(app: Path) -> CheckReport:
    """The CA file the embedded Python verifies HTTPS against is in the bundle and usable.

    The ``_ssl`` and ``_hashlib`` modules are not checked: this repository does not pin the
    framework names the BeeWare install step gives them.
    """
    relative = Path("app_packages") / trust_roots.RELATIVE_PEM
    found = trust_roots.problems(app / relative, label=relative.as_posix())
    return CheckReport("trust store", tuple(found))


def check_store_profile(profile: Mapping[str, object]) -> CheckReport:
    """A decoded embedded.mobileprovision that an App Store build carries: no device list."""
    entitlements = profile.get("Entitlements", {})
    problems = []
    if profile.get("ProvisionedDevices") or profile.get("ProvisionsAllDevices"):
        problems.append("the embedded profile is a development or ad hoc profile, not App Store")
    if isinstance(entitlements, dict) and entitlements.get("get-task-allow"):
        problems.append("the embedded profile allows debugging (get-task-allow)")
    return CheckReport(
        "profile", tuple(problems), facts={"type": "app-store" if not problems else "other"}
    )


def decode_profile(app: Path) -> Mapping[str, object] | None:
    embedded = app / "embedded.mobileprovision"
    if not embedded.is_file():
        return None
    return plistlib.loads(capture(["security", "cms", "-D", "-i", str(embedded)]).encode())


def check_signature(app: Path) -> CheckReport:
    try:
        capture(["codesign", "--verify", "--deep", "--strict", str(app)])
    except RuntimeError as error:
        return CheckReport("signature", (str(error),))
    return CheckReport("signature")


def load_privacy_contract(path: Path = PRIVACY_CONTRACT) -> Mapping[str, Mapping[str, list[str]]]:
    return json.loads(path.read_text(encoding="utf-8"))["categories"]


def xcrun_nm(binary: Path, flags: list[str]) -> str:
    return capture(["xcrun", "nm", *flags, str(binary)])


def imported_symbols(app: Path, runner: NmRunner = xcrun_nm) -> dict[str, frozenset[str]]:
    """Undefined symbols of every Mach-O in the bundle, keyed by its bundle-relative path."""
    imports = {}
    for path in sorted(app.rglob("*")):
        if path.is_file() and not path.is_symlink() and is_macho(path):
            imports[path.relative_to(app).as_posix()] = frozenset(
                runner(path, ["-u", "-j"]).split()
            )
    return imports


def exported_symbols(binary: Path, runner: NmRunner = xcrun_nm) -> frozenset[str]:
    return frozenset(
        name.removeprefix("_") for name in runner(binary, ["-gU", "-j"]).split() if name
    )


@dataclass(frozen=True)
class NativeFramework:
    """One framework the app embeds: where it sits in the bundle and what it may export."""

    label: str
    binary: Path
    manifest: Path
    exports: frozenset[str]
    size_budget: int


def check_ffmpeg_framework(app: Path, runner: NmRunner = xcrun_nm) -> CheckReport:
    framework = NativeFramework(
        "ffmpeg",
        FFMPEG_BINARY,
        FFMPEG_PRIVACY_MANIFEST,
        FFMPEG_EXPORTS,
        FFMPEG_SIZE_BUDGET,
    )
    return check_native_framework(app, framework, FFMPEG_EMBEDDED, runner)


def check_whisper_framework(app: Path, runner: NmRunner = xcrun_nm) -> CheckReport:
    framework = NativeFramework(
        "whisper",
        WHISPER_BINARY,
        WHISPER_PRIVACY_MANIFEST,
        WHISPER_EXPORTS,
        WHISPER_SIZE_BUDGET,
    )
    return check_native_framework(app, framework, WHISPER_EMBEDDED, runner)


def check_native_framework(
    app: Path, framework: NativeFramework, embedded: bool, runner: NmRunner = xcrun_nm
) -> CheckReport:
    label = f"{framework.label} framework"
    binary_path = framework.binary
    product = binary_path.name
    if not embedded:
        folder = app / binary_path.parent
        if folder.exists() or folder.is_symlink():
            return CheckReport(
                label,
                (
                    f"{binary_path.parent.as_posix()} is in the bundle but "
                    f"{framework.label.upper()}_EMBEDDED is False",
                ),
            )
        return CheckReport(label, facts={"status": "not embedded"})
    binary = app / binary_path
    if binary.is_symlink() or not binary.is_file():
        return CheckReport(label, (f"{binary_path.as_posix()} is missing",))
    problems: list[str] = []
    try:
        if not is_macho(binary):
            problems.append(f"{binary_path.as_posix()} is not a Mach-O file")
        size = binary.stat().st_size
    except OSError as error:
        return CheckReport(label, (f"{binary_path.as_posix()} is unreadable: {error}",))
    if size > framework.size_budget:
        problems.append(f"{product} is {size} bytes, over the {framework.size_budget} byte budget")
    exported = set(exported_symbols(binary, runner))
    problems += [
        f"{product} does not export {name}" for name in sorted(framework.exports - exported)
    ]
    problems += [
        f"{product} exports unexpected {name}" for name in sorted(exported - framework.exports)
    ]
    problems += extra_macho_problems(app, binary_path)
    problems += framework_privacy_problems(app, framework.manifest)
    return CheckReport(label, tuple(problems), facts={"size": size, "exports": sorted(exported)})


def extra_macho_problems(app: Path, binary_path: Path) -> list[str]:
    """The export check reads one binary, so a second Mach-O in the framework folder (an unchecked
    library that the app would load and sign) is a problem of its own."""
    problems = []
    for path in sorted((app / binary_path.parent).rglob("*")):
        if path.is_symlink() or not path.is_file() or path == app / binary_path:
            continue
        relative = path.relative_to(app).as_posix()
        try:
            if is_macho(path):
                problems.append(f"{relative} is a second Mach-O file in {binary_path.parent.name}")
        except OSError as error:
            problems.append(f"{relative} is unreadable: {error}")
    return problems


def framework_privacy_problems(app: Path, relative: Path) -> list[str]:
    """A third-party framework ships its own privacy manifest, so the one at the bundle root does
    not cover it."""
    manifest = app / relative
    name = relative.as_posix()
    if manifest.is_symlink() or not manifest.is_file():
        return [f"{name} is missing"]
    try:
        loaded = plistlib.loads(manifest.read_bytes())
    except (ValueError, OSError, *PLIST_ERRORS):
        return [f"{name} is not a property list"]
    return [] if isinstance(loaded, dict) else [f"{name} is not a property list"]


def used_categories(
    imports: Mapping[str, frozenset[str]], contract: Mapping[str, Mapping[str, list[str]]]
) -> dict[str, list[str]]:
    return {
        category: [name for name, symbols in imports.items() if symbols & set(row["symbols"])]
        for category, row in contract.items()
        if any(symbols & set(row["symbols"]) for symbols in imports.values())
    }


def declared_categories(manifest: Mapping[str, Any]) -> dict[str, list[str]]:
    declared = {}
    for entry in manifest.get("NSPrivacyAccessedAPITypes", []):
        declared[entry["NSPrivacyAccessedAPIType"]] = list(entry["NSPrivacyAccessedAPITypeReasons"])
    return declared


def check_privacy(
    imports: Mapping[str, frozenset[str]],
    manifest: Mapping[str, object] | None,
    contract: Mapping[str, Mapping[str, list[str]]],
) -> CheckReport:
    """Used but undeclared fails; declared but unused warns; a reason the contract does not list
    fails. The manifest read is the one inside the built bundle."""
    if manifest is None:
        return CheckReport("privacy", ("the built app has no PrivacyInfo.xcprivacy",))
    used = used_categories(imports, contract)
    declared = declared_categories(manifest)
    problems = [
        f"{category} is used by {', '.join(names[:3])}{' ...' if len(names) > 3 else ''} but not declared"
        for category, names in used.items()
        if category not in declared
    ]
    problems += [
        f"{category} lists reason {reason}, which is not in contracts/ios-privacy.json"
        for category, reasons in declared.items()
        for reason in reasons
        if category in contract and reason not in contract[category]["reasons"]
    ]
    problems += [
        f"{category} lists no reason" for category, reasons in declared.items() if not reasons
    ]
    warnings = [
        f"{category} is declared but no binary imports it"
        for category in declared
        if category not in used
    ]
    facts = {category: len(names) for category, names in used.items()}
    return CheckReport("privacy", tuple(problems), tuple(warnings), facts)


def read_manifest(app: Path) -> Mapping[str, object] | None:
    path = app / "PrivacyInfo.xcprivacy"
    return plistlib.loads(path.read_bytes()) if path.is_file() else None
