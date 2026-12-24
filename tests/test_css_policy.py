"""CSS/JS theme policy: rem, tokens, consent-gated exceptions.

Does not strip comments — `!important` / `@layer` / viewport-size `@media`
are allowed only when a matching `stylelint-disable` includes
`-- user-approved:`.
"""

from __future__ import annotations

import re
import sys
from bisect import bisect_right
from pathlib import Path
from typing import NamedTuple

import pytest

ROOT = Path(__file__).resolve().parents[1]
_CSS_ROOTS: tuple[Path, ...] = (
    ROOT / "gui/web/src/styles",
    ROOT / "gui/web/public",
    ROOT / "deploy",
    ROOT / "ux/assets",
    ROOT / "docs-site/assets",
    ROOT / "src/podcast_relay/static",
    ROOT / "gui/desktop/splash",
)
_JS_ROOT = ROOT / "gui/web/src"
_SRC_ROOT = ROOT / "src"
_PY_CSS_COLOR = re.compile(
    r"(?:^|[{;,\s])(?:color|background(?:-color)?|border-color|fill|stroke)\s*:\s*"
    r"(?:\#[0-9a-fA-F]{3,8}|rgba?\(|hsla?\()",
)
_APPROVED = re.compile(r"--\s*user-approved:\s*\S")
_DISABLE = re.compile(r"stylelint-disable(?P<kind>-next-line|-line)?\s+(?P<body>[^;\n*]+)")
_ENABLE = re.compile(r"stylelint-enable(?:\s+(?P<rules>[^;\n*]+))?")
_PX = re.compile(r"(?<![\w.-])(-?\d+(?:\.\d+)?)px\b")
# Sync with gui/web/stylelint.config.js meowtec/no-px ignore ["1px", "-1px"].
_HAIRLINE_PX = 1.0
_VIEWPORT_MEDIA = re.compile(
    r"@media(?:(?!\{).)*\(\s*(?:min-|max-)?(?:width|height)\s*:",
    re.DOTALL,
)
_FONT_62 = re.compile(r"font-size\s*:\s*62\.5%")
_FONT_SUBSET_IMPORT = re.compile(
    r"@fontsource/(?P<family>[\w-]+)/latin-(?P<ext>ext-)?(?P<face>\d+[\w-]*)\.css"
)
_IMPORTANT = re.compile(r"!important", re.IGNORECASE)
_LAYER = re.compile(r"@layer\b")
_JS_STYLE_COLOR = re.compile(
    r"""\b(?:color|background|backgroundColor|borderColor|fill|stroke)\s*:\s*"""
    r"""['"](?:\#|rgba?\(|hsla?\()""",
)
_JS_STYLE_TYPE = re.compile(
    r"""\bfontSize\s*:\s*(?!['"]var\()(?:\d+|['"][^'"]*(?:px|rem|em)['"])""",
)
_JS_STYLE_SPACE = re.compile(
    r"""\b(?P<prop>padding(?:Top|Right|Bottom|Left)?|margin(?:Top|Right|Bottom|Left)?|"""
    r"""gap|rowGap|columnGap|borderRadius)\s*:\s*"""
    r"""(?!['"]var\()(?!0\b)(?!['"]0(?:px)?['"])"""
    r"""(?:\d+|['"][^'"]+)""",
)
# Token tier discipline (see docs/design-tokens.md): primitives are raw
# literals; theme files map primitives onto semantic roles and never author
# raw color. brand-tokens.css is exempt — its copies ship to splash/relay
# static contexts that never load primitives.css, so it stays self-contained.
_PRIMITIVES_CSS = ROOT / "gui/web/src/styles/theme/primitives.css"
_THEME_DIR = ROOT / "gui/web/src/styles/theme"
_THEME_FIXED_CSS = _THEME_DIR / "theme-fixed.css"
_THEME_CSS = (_THEME_DIR / "theme-dark.css", _THEME_DIR / "theme-light.css", _THEME_FIXED_CSS)
_TOKENS_CSS = _THEME_DIR / "tokens.css"
_PARTIALS_DIR = ROOT / "gui/web/src/styles/partials"
_STUDIO_COLOR_ALIASES = (
    "border",
    "border-strong",
    "text",
    "text-dim",
    "text-muted",
    "text-unmapped",
    "accent",
    "accent-fg",
    "accent-solid",
    "accent-on-solid",
    "badge-bg",
    "badge-fg",
    "selection",
    "warning",
    "warning-subtle",
    "warning-muted",
    "warning-strong",
    "danger",
    "danger-muted",
    "danger-subtle",
    "success",
    "success-subtle",
    "success-muted",
    "success-strong",
    "success-solid",
    "clip-dialogue-0",
    "clip-dialogue-1",
    "clip-dialogue-2",
    "clip-music",
    "clip-sfx",
    "presence-0",
    "presence-1",
    "presence-2",
    "presence-3",
    "presence-4",
    "presence-5",
    "presence-6",
    "presence-7",
    "pending-edit",
    "pending-edit-stripe",
    "pending-mute",
    "applied-edit",
    "envelope-line",
    "marker",
    "social-marker",
    "comment-marker",
    "clipping-marker",
    "clipping-region",
    "scrim",
    "shadow",
    "shadow-soft",
)
_STUDIO_COLOR_ALIAS_REF = re.compile(
    r"(?<![\w-])--(" + "|".join(map(re.escape, _STUDIO_COLOR_ALIASES)) + r")(?![\w-])"
)
_PRIMITIVE_REF = re.compile(r"var\(\s*--primitive-")
_CSS_VAR_REF = re.compile(r"var\(\s*--")
_CSS_HEX = re.compile(r"#[0-9a-fA-F]{3,8}\b")
# One left-to-right pass over comments, strings and url()s, whichever starts
# first: a "/*" inside a string, or a quote inside a comment, is just text.
_CSS_TOKEN = re.compile(
    r"(?P<comment>/\*.*?\*/)"
    r"|\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'"
    r"|url\((?:\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|[^)\"'])*\)",
    re.DOTALL | re.IGNORECASE,
)


def _lex(text: str) -> tuple[str, str]:
    """(code, structure). Code blanks comments, keeping their newlines so lines
    still match; structure also masks strings and url()s, whose braces and
    semicolons are not CSS syntax."""
    code: list[str] = []
    structure: list[str] = []
    pos = 0
    for match in _CSS_TOKEN.finditer(text):
        plain, token = text[pos : match.start()], match.group(0)
        if match.group("comment"):
            blank = "\n" * token.count("\n")
            code += [plain, blank]
            structure += [plain, blank]
        else:
            code += [plain, token]
            structure += [plain, re.sub(r"[^\n]", "_", token)]
        pos = match.end()
    code.append(text[pos:])
    structure.append(text[pos:])
    return "".join(code), "".join(structure)


def _blank_comments(text: str) -> str:
    """CSS with comments removed but their newlines kept, so lines still match."""
    return _lex(text)[0]


def _partial_files() -> list[Path]:
    return sorted(_PARTIALS_DIR.rglob("*.css"))


def _css_files() -> list[Path]:
    files: list[Path] = []
    for root in _CSS_ROOTS:
        if root.is_dir():
            files.extend(sorted(root.rglob("*.css")))
    return files


def _js_files() -> list[Path]:
    files: list[Path] = []
    for path in sorted(_JS_ROOT.rglob("*.ts")):
        files.append(path)
    for path in sorted(_JS_ROOT.rglob("*.tsx")):
        files.append(path)
    return files


def _split_rules(raw: str | None) -> set[str]:
    if not raw:
        return set()
    return {part.strip() for part in raw.split(",") if part.strip()}


def _scan_css(path: Path) -> list[str]:
    hits: list[str] = []
    rel = path.relative_to(ROOT)
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    code_lines = _blank_comments(text).splitlines()
    block: set[str] = set()
    pending_next: set[str] = set()
    active_at: dict[int, set[str]] = {}
    for i, line in enumerate(lines, 1):
        loc = f"{rel}:{i}"
        code = code_lines[i - 1]
        active = set(block)
        if pending_next:
            active |= pending_next
            pending_next = set()
        for match in _DISABLE.finditer(line):
            body = match.group("body").strip()
            rules_part = body.partition(" -- ")[0]
            rules = _split_rules(rules_part)
            if not _APPROVED.search(line):
                hits.append(
                    f"{loc}: stylelint-disable must include "
                    f"`-- user-approved: reason` ({line.strip()})"
                )
                continue
            kind = match.group("kind")
            if kind == "-next-line":
                pending_next |= rules
            elif kind == "-line":
                active |= rules
            else:
                block |= rules
        for match in _ENABLE.finditer(line):
            rules = _split_rules(match.group("rules"))
            if not rules:
                block.clear()
            else:
                block -= rules
        active_at[i] = set(active)
        if _FONT_62.search(code):
            hits.append(f"{loc}: font-size 62.5% is banned (no exceptions)")
        if _IMPORTANT.search(code) and "declaration-no-important" not in active:
            hits.append(f"{loc}: !important needs `stylelint-disable` + `-- user-approved:`")
        if _LAYER.search(code) and "at-rule-disallowed-list" not in active:
            hits.append(f"{loc}: @layer needs `stylelint-disable` + `-- user-approved:`")
        for px in _PX.finditer(code):
            if abs(float(px.group(1))) == _HAIRLINE_PX:
                continue
            if "meowtec/no-px" not in active:
                hits.append(
                    f"{loc}: `{px.group(0)}` needs "
                    "`stylelint-disable` + `-- user-approved:` "
                    "(or use rem / a theme token)"
                )
    for match in _VIEWPORT_MEDIA.finditer(text):
        line_no = text[: match.start()].count("\n") + 1
        loc = f"{rel}:{line_no}"
        if "media-feature-name-disallowed-list" not in active_at.get(line_no, set()):
            hits.append(
                f"{loc}: viewport-size @media needs `stylelint-disable` + `-- user-approved:`"
            )
    return hits


def test_stylelint_disables_require_user_approved() -> None:
    hits: list[str] = []
    for path in _css_files():
        hits.extend(h for h in _scan_css(path) if "stylelint-disable must include" in h)
    assert not hits, "unapproved Stylelint disables:\n" + "\n".join(hits)


def test_important_and_layer_are_consent_gated() -> None:
    hits: list[str] = []
    for path in _css_files():
        hits.extend(h for h in _scan_css(path) if "!important" in h or "@layer" in h)
    assert not hits, "unapproved !important / @layer:\n" + "\n".join(hits)


def test_viewport_size_media_is_consent_gated() -> None:
    hits: list[str] = []
    for path in _css_files():
        hits.extend(h for h in _scan_css(path) if "viewport-size @media" in h)
    assert not hits, "unapproved viewport-size @media:\n" + "\n".join(hits)


def test_px_outside_hairlines_is_consent_gated() -> None:
    hits: list[str] = []
    for path in _css_files():
        hits.extend(h for h in _scan_css(path) if "px`" in h)
    assert not hits, "unapproved px:\n" + "\n".join(hits)


def test_root_font_size_62_5_percent_banned() -> None:
    hits: list[str] = []
    for path in _css_files():
        hits.extend(h for h in _scan_css(path) if "62.5%" in h)
    assert not hits, "62.5% root font-size:\n" + "\n".join(hits)


def test_js_inline_styles_use_theme_tokens() -> None:
    hits: list[str] = []
    for path in _js_files():
        text = path.read_text(encoding="utf-8")
        rel = path.relative_to(ROOT)
        for i, line in enumerate(text.splitlines(), 1):
            if _JS_STYLE_COLOR.search(line):
                hits.append(f"{rel}:{i}: hardcoded color (use var(--…))")
            if _JS_STYLE_TYPE.search(line):
                hits.append(f"{rel}:{i}: hardcoded fontSize (use var(--font-size-*))")
            if _JS_STYLE_SPACE.search(line):
                hits.append(f"{rel}:{i}: hardcoded padding/margin/gap/radius (use var(--space-*))")
    assert not hits, "JS inline style magic numbers:\n" + "\n".join(hits)


def test_viewport_media_regex_spans_newlines() -> None:
    assert _VIEWPORT_MEDIA.search("@media\n  (max-width: 40rem)")
    assert _VIEWPORT_MEDIA.search("@media (max-height: 40rem)")
    assert not _VIEWPORT_MEDIA.search("@media (hover: hover)")


def test_js_inline_space_flags_gap_and_radius() -> None:
    assert _JS_STYLE_SPACE.search("gap: 8")
    assert _JS_STYLE_SPACE.search('borderRadius: "4px"')
    assert _JS_STYLE_SPACE.search("rowGap: 12")
    assert not _JS_STYLE_SPACE.search('gap: "var(--space-1)"')
    assert not _JS_STYLE_SPACE.search('padding: "var(--space-2)"')
    assert not _JS_STYLE_SPACE.search("padding: 0")


def _latin_ext_after_latin(text: str) -> list[str]:
    """Fontsource `latin-ext-*` imports that follow their `latin-*` twin."""
    latin: set[tuple[str, str]] = set()
    late: list[str] = []
    for match in _FONT_SUBSET_IMPORT.finditer(_blank_comments(text)):
        face = (match["family"], match["face"])
        if not match["ext"]:
            latin.add(face)
        elif face in latin:
            late.append("{}/latin-ext-{}".format(*face))
    return late


def test_latin_ext_fonts_are_imported_before_latin() -> None:
    # The per-subset files carry no unicode-range: the last face declared is tried first.
    late = {
        str(path.relative_to(ROOT)): found
        for path in _css_files()
        if (found := _latin_ext_after_latin(path.read_text(encoding="utf-8")))
    }
    assert not late, f"import latin-ext before latin: {late}"


def test_latin_ext_order_scan() -> None:
    latin = '@import "@fontsource/x/latin-400.css";\n'
    ext = '@import "@fontsource/x/latin-ext-400.css";\n'
    assert _latin_ext_after_latin(ext + latin) == []
    assert _latin_ext_after_latin(latin + ext) == ["x/latin-ext-400"]


def _py_files() -> list[Path]:
    return sorted(p for p in _SRC_ROOT.rglob("*.py") if p.is_file())


def test_python_does_not_author_css_colors() -> None:
    """Embedded HTML/CSS in Python must use var(--…); hex lives in theme CSS files.

    Stylelint never sees relay/splash HTML authored in .py, so this is the gate
    that would have caught ``color:#222`` in ``podcast_relay/app.py``.
    """
    hits: list[str] = []
    for path in _py_files():
        rel = path.relative_to(ROOT)
        for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if _PY_CSS_COLOR.search(line):
                hits.append(f"{rel}:{i}: hardcoded color in Python (use a .css file + var(--…))")
    assert not hits, "Python-authored CSS colors:\n" + "\n".join(hits)


def test_python_css_color_regex_catches_hex() -> None:
    assert _PY_CSS_COLOR.search("color:#222")
    assert _PY_CSS_COLOR.search("background:#f2f2f2")
    assert not _PY_CSS_COLOR.search("color: var(--color-text-primary)")
    assert not _PY_CSS_COLOR.search("background: var(--color-bg-elevated)")


def _declaration_values(text: str) -> list[tuple[int, str]]:
    """(line_no, value) for each `--prop: value;` declaration, comments blanked."""
    return [(d.line, d.value) for d in _declarations(text) if d.prop.startswith("--")]


def test_primitives_are_raw_values() -> None:
    """Primitive tier: literals only — a primitive referencing var(--…) is a
    semantic token wearing the wrong name."""
    rel = _PRIMITIVES_CSS.relative_to(ROOT)
    hits = [
        f"{rel}:{line}: primitive references var(--…) ({value.strip()[:60]})"
        for line, value in _declaration_values(_PRIMITIVES_CSS.read_text(encoding="utf-8"))
        if _CSS_VAR_REF.search(value)
    ]
    assert not hits, "primitives must be raw values:\n" + "\n".join(hits)


def test_theme_files_use_primitives_not_raw_hex() -> None:
    """Semantic tier: theme-dark/light map primitives onto --color-* roles and
    never author raw hex. (brand-tokens.css is exempt: self-contained mirror.)"""
    hits: list[str] = []
    for path in _THEME_CSS:
        rel = path.relative_to(ROOT)
        text = _blank_comments(path.read_text(encoding="utf-8"))
        for i, line in enumerate(text.splitlines(), 1):
            for m in _CSS_HEX.finditer(line):
                hits.append(f"{rel}:{i}: raw {m.group(0)} (use var(--primitive-*))")
    assert not hits, "raw hex in theme files:\n" + "\n".join(hits)


def test_partials_never_read_primitives() -> None:
    """Component tier: partials consume semantic roles only. Reading
    --primitive-* from a partial skips the theme and fixed tiers."""
    hits: list[str] = []
    for path in _partial_files():
        rel = path.relative_to(ROOT)
        text = _blank_comments(path.read_text(encoding="utf-8"))
        for i, line in enumerate(text.splitlines(), 1):
            if _PRIMITIVE_REF.search(line):
                hits.append(f"{rel}:{i}: reads a primitive (map it in a theme file)")
    assert not hits, "partials must not read primitives:\n" + "\n".join(hits)


def test_placeholder_rule_uses_a_color_role() -> None:
    """#5078: a `::placeholder` rule colours itself with a `--color-*` role, never a
    primitive or a literal (stylelint already rejects raw hex in partials)."""
    hits: list[str] = []
    seen = 0
    for path in _partial_files():
        for d in _file_declarations(path):
            if any("::placeholder" in p for p in d.preludes) and d.prop == "color":
                seen += 1
                if not re.fullmatch(r"var\(--color-[\w-]+\)", d.value.strip()):
                    hits.append(f"{path.relative_to(ROOT)}:{d.line}: {d.value}")
    assert seen, "base.css must declare the ::placeholder colour"
    assert not hits, "placeholder colour must be a var(--color-*) role:\n" + "\n".join(hits)


def test_color_roles_live_in_theme_tier_files() -> None:
    """tokens.css holds scale, layout and composite tokens; every --color-*
    role that maps a primitive lives in theme-dark/light/fixed.css."""
    hits = [
        f"{_TOKENS_CSS.relative_to(ROOT)}:{d.line}: {d.prop}: {d.value[:60]}"
        for d in _file_declarations(_TOKENS_CSS)
        if d.prop.startswith("--color-") and _PRIMITIVE_REF.search(d.value)
    ]
    assert not hits, "color roles belong in a theme tier file:\n" + "\n".join(hits)


def test_fixed_tier_reads_only_primitives_and_its_own_roles() -> None:
    """theme-fixed.css must look the same in both themes, so it may read only
    primitives and roles it defines itself. A themed role (e.g. the overlay
    whites, which turn dark in light mode) would leak the theme into the
    fixed-dark transport."""
    path = _THEME_FIXED_CSS
    text = _blank_comments(path.read_text(encoding="utf-8"))
    defined = set(_CUSTOM_PROP_DEF.findall(text))
    hits = [
        f"{path.relative_to(ROOT)}: reads themed {name}"
        for name in sorted(set(_CUSTOM_PROP_USE.findall(text)))
        if not name.startswith("--primitive-") and name not in defined
    ]
    assert not hits, "fixed tier must not read themed roles:\n" + "\n".join(hits)


def test_tier_regex_helpers() -> None:
    assert _CSS_VAR_REF.search("color: var(--primitive-neutral-900)")
    assert not _CSS_VAR_REF.search("color: #0f0e0c")
    assert _CSS_HEX.search("#0f0e0c")
    assert not _CSS_HEX.search("var(--primitive-neutral-900)")
    assert _PRIMITIVE_REF.search("mask: var(--primitive-black)")
    assert not _PRIMITIVE_REF.search("color: var(--color-text-primary)")
    assert _declaration_values("--a: #fff;\n--b: var(--a);")[0] == (1, "#fff")
    # hex inside comments is not a declaration value
    assert _declaration_values("/* #fff */\n--a: var(--b);") == [(2, "var(--b)")]


_CUSTOM_PROP_DEF = re.compile(r"(--[\w-]+)\s*:")
_CUSTOM_PROP_USE = re.compile(r"var\(\s*(--[\w-]+)")
_TS_PROP_READ = re.compile(r"getPropertyValue\(\s*[\"'](--[\w-]+)[\"']")
_TS_PROP_SET = re.compile(r"[\"'](--[\w-]+)[\"']\s*:|setProperty\(\s*[\"'](--[\w-]+)")
# Template prefixes composed at runtime (e.g. `--color-bg-${rung}`).
_DYNAMIC_PROP_PREFIXES = ("--color-",)


def test_studio_references_only_defined_custom_properties() -> None:
    """An undefined var() silently invalidates the whole declaration (#20: dashed
    edit ghosts and the undo toast size never rendered). Every custom property a
    Studio stylesheet or script reads must be defined by a stylesheet or set
    inline by a component."""
    css_files = sorted(_JS_ROOT.rglob("*.css"))
    all_scripts = _js_files()
    script_files = [
        path for path in all_scripts if ".test." not in path.name and ".stories." not in path.name
    ]
    # Stories render what ships, so their var() reads must resolve too; they
    # never count as defining a property (production doesn't load them).
    story_files = [path for path in all_scripts if ".stories." in path.name]
    defined: set[str] = set()
    for path in css_files:
        defined.update(_CUSTOM_PROP_DEF.findall(_blank_comments(path.read_text())))
    for path in script_files:
        for first, second in _TS_PROP_SET.findall(path.read_text()):
            defined.add(first or second)
    missing: list[str] = []
    for path in [*css_files, *script_files, *story_files]:
        text = path.read_text()
        if path.suffix == ".css":
            text = _blank_comments(text)
        used = {*_CUSTOM_PROP_USE.findall(text), *_TS_PROP_READ.findall(text)}
        for name in sorted(used - defined):
            # Template reads (`var(--color-bg-${rung})`) capture only a prefix.
            if name.endswith("-") and name.startswith(_DYNAMIC_PROP_PREFIXES):
                continue
            missing.append(f"{path.relative_to(ROOT)}: {name}")
    assert not missing, "undefined custom properties:\n" + "\n".join(missing)


def test_presence_namespace_concatenation_is_not_exempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_root = tmp_path / "src"
    source_root.mkdir()
    (source_root / "colors.ts").write_text(
        'const color = "var(--presence-" + index + ")";\n', encoding="utf-8"
    )
    monkeypatch.setattr(sys.modules[__name__], "ROOT", tmp_path)
    monkeypatch.setattr(sys.modules[__name__], "_JS_ROOT", source_root)

    with pytest.raises(AssertionError, match="--presence-"):
        test_studio_references_only_defined_custom_properties()


def test_studio_color_aliases_are_removed_after_consumers_migrate() -> None:
    tokens = _TOKENS_CSS.read_text()
    declaration = re.compile(r"^\s*--(?P<name>[\w-]+)\s*:", re.MULTILINE)
    declared = set(declaration.findall(_blank_comments(tokens)))
    remaining_definitions = sorted(set(_STUDIO_COLOR_ALIASES) & declared)

    source_roots = (ROOT / "gui/web/src", ROOT / "gui/web/e2e")
    references: list[str] = []
    for root in source_roots:
        for path in sorted(root.rglob("*")):
            if not path.is_file() or path.suffix not in {".css", ".ts", ".tsx", ".html"}:
                continue
            text = path.read_text()
            used = set(_STUDIO_COLOR_ALIAS_REF.findall(text))
            for name in _STUDIO_COLOR_ALIASES:
                if name in used:
                    references.append(f"{path.relative_to(ROOT)}: --{name}")
            if re.search(r"--presence-\$\{", text):
                references.append(f"{path.relative_to(ROOT)}: dynamic --presence- lookup")

    assert not remaining_definitions, f"legacy alias declarations remain: {remaining_definitions}"
    assert not references, "legacy Studio alias references remain:\n" + "\n".join(references)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (
            "--text-muted --border-strong --border --text --border --text-muted",
            ["--border", "--border-strong", "--text", "--text-muted"],
        ),
        ("x--text _--border --text_ --text-new --border-stronger", []),
        ("(--text) /--border; --text-muted.", ["--border", "--text", "--text-muted"]),
        ("var(--presence-${index})", ["dynamic --presence- lookup"]),
    ],
)
def test_legacy_alias_scan_preserves_boundaries_uniqueness_and_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str, expected: list[str]
) -> None:
    tokens = tmp_path / "tokens.css"
    tokens.write_text("", encoding="utf-8")
    source_root = tmp_path / "gui/web/src"
    source_root.mkdir(parents=True)
    (source_root / "planted.ts").write_text(source, encoding="utf-8")
    monkeypatch.setattr(sys.modules[__name__], "ROOT", tmp_path)
    monkeypatch.setattr(sys.modules[__name__], "_TOKENS_CSS", tokens)
    if expected:
        with pytest.raises(AssertionError) as caught:
            test_studio_color_aliases_are_removed_after_consumers_migrate()
        lines = str(caught.value).splitlines()
        assert lines[0] == "legacy Studio alias references remain:"
        assert [line.strip() for line in lines if line.strip().startswith("gui/")] == [
            f"gui/web/src/planted.ts: {name}" for name in expected
        ]
    else:
        test_studio_color_aliases_are_removed_after_consumers_migrate()


def test_legacy_alias_declarations_still_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tokens = tmp_path / "tokens.css"
    tokens.write_text(":root {\n--text: red;\n}", encoding="utf-8")
    monkeypatch.setattr(sys.modules[__name__], "ROOT", tmp_path)
    monkeypatch.setattr(sys.modules[__name__], "_TOKENS_CSS", tokens)
    with pytest.raises(AssertionError, match="legacy alias declarations remain: "):
        test_studio_color_aliases_are_removed_after_consumers_migrate()


class _Declaration(NamedTuple):
    line: int
    prop: str
    value: str
    # Enclosing rule and at-rule preludes, outermost first.
    preludes: tuple[str, ...]


def _declarations(text: str) -> list[_Declaration]:
    """Every declaration with its line and enclosing preludes. Comments are
    blanked (lines kept); strings and url()s never open or close a block."""
    code, structure = _lex(text)
    newlines = [index for index, char in enumerate(code) if char == "\n"]
    found: list[_Declaration] = []
    stack: list[str] = []
    start = 0
    for index, char in enumerate(structure):
        if char not in "{};":
            continue
        segment = code[start:index]
        if char == "{":
            stack.append(" ".join(segment.split()))
        elif ":" in structure[start:index] and not segment.lstrip().startswith("@"):
            prop, _, value = segment.partition(":")
            line = bisect_right(newlines, start + len(segment) - len(segment.lstrip()) - 1) + 1
            found.append(_Declaration(line, prop.strip(), " ".join(value.split()), tuple(stack)))
        if char == "}" and stack:
            stack.pop()
        start = index + 1
    return found


def _file_declarations(path: Path) -> list[_Declaration]:
    return _declarations(path.read_text(encoding="utf-8"))


_MOTION_PROP = re.compile(
    r"(?:-(?:webkit|moz)-)?(?:transition|animation)(?:-duration|-delay)?", re.IGNORECASE
)
_DURATION = re.compile(r"(?<![\w.-])-?(\d*\.?\d+(?:e[+-]?\d+)?)m?s\b", re.IGNORECASE)
# Exactly this query: no `not`, no list, so reduced motion never matches it.
_NO_PREFERENCE = re.compile(r"@media \(prefers-reduced-motion: no-preference\)", re.IGNORECASE)


def _motion_declarations(path: Path) -> list[_Declaration]:
    return [d for d in _file_declarations(path) if _MOTION_PROP.fullmatch(d.prop)]


def _raw_durations(value: str) -> list[str]:
    """Literal times, zero included: Stylelint rejects any unit here too."""
    return [m.group(0) for m in _DURATION.finditer(value)]


def _moves(value: str) -> bool:
    """A motion value that animates: a timed token or a non-zero literal."""
    timed = any(float(m.group(1)) for m in _DURATION.finditer(value))
    return value.lower() != "none" and bool(_CUSTOM_PROP_USE.search(value) or timed)


def test_partial_motion_uses_motion_tokens() -> None:
    """Chrome motion shares one vocabulary (docs/design-tokens.md § Motion):
    every transition and animation, loops included, times with --motion-*.
    Stylelint's declaration-property-unit-disallowed-list is the editor twin."""
    hits: list[str] = []
    for path in _partial_files():
        rel = path.relative_to(ROOT)
        for d in _motion_declarations(path):
            foreign = [
                n for n in _CUSTOM_PROP_USE.findall(d.value) if not n.startswith("--motion-")
            ]
            if _raw_durations(d.value) or foreign:
                hits.append(f"{rel}:{d.line}: {d.prop}: {d.value} (use var(--motion-*))")
    assert not hits, "motion not timed with --motion-* in partials:\n" + "\n".join(hits)


def test_partial_motion_respects_reduced_motion() -> None:
    """Animate only inside `@media (prefers-reduced-motion: no-preference)`,
    loops included. Anywhere else, `reduce` blocks too, motion may only stop."""
    hits: list[str] = []
    for path in _partial_files():
        rel = path.relative_to(ROOT)
        for d in _motion_declarations(path):
            if _moves(d.value) and not any(_NO_PREFERENCE.fullmatch(p) for p in d.preludes):
                hits.append(f"{rel}:{d.line}: {d.prop}: {d.value} (wrap in no-preference)")
    assert not hits, "motion outside prefers-reduced-motion guards:\n" + "\n".join(hits)


def test_declaration_scanner() -> None:
    css = """
    .a { transition: color 150ms ease; }
    /* a comment
       over two lines */
    @media (prefers-reduced-motion: no-preference) {
      .b::before { content: "{ /*"; animation: x var(--motion-panel); }
      .c { background: url("data:image/svg+xml,<svg>}</svg>"); }
    }
    .d { transition: none }
    /* a later comment: a "/*" lexed inside the string above would reach this */
    """
    no_pref = "@media (prefers-reduced-motion: no-preference)"
    assert _declarations(css) == [
        (2, "transition", "color 150ms ease", (".a",)),
        (6, "content", '"{ /*"', (no_pref, ".b::before")),
        (6, "animation", "x var(--motion-panel)", (no_pref, ".b::before")),
        (7, "background", 'url("data:image/svg+xml,<svg>}</svg>")', (no_pref, ".c")),
        (9, "transition", "none", (".d",)),
    ]
    assert [d.prop for d in _declarations(css) if _MOTION_PROP.fullmatch(d.prop)] == [
        "transition",
        "animation",
        "transition",
    ]


def test_motion_policy_helpers() -> None:
    assert _MOTION_PROP.fullmatch("-webkit-animation-delay")
    assert _MOTION_PROP.fullmatch("Transition-Duration")
    assert _MOTION_PROP.fullmatch("-moz-transition")
    assert not _MOTION_PROP.fullmatch("transition-property")
    assert _raw_durations("x .2s, y 200MS, z 0ms, v 1.5s") == [".2s", "200MS", "0ms", "1.5s"]
    assert _raw_durations("x -150ms, y 1e3ms") == ["-150ms", "1e3ms"]
    assert _moves("x 1e3ms")
    assert _raw_durations("color var(--motion-hover) cubic-bezier(0.2, 0, 0, 1)") == []
    assert not _moves("none")
    assert not _moves("opacity 0s")
    assert _moves("x var(--motion-loop-rec) infinite")
    assert _NO_PREFERENCE.fullmatch("@media (prefers-reduced-motion: no-preference)")
    assert not _NO_PREFERENCE.fullmatch(
        "@media not all and (prefers-reduced-motion: no-preference)"
    )
    assert not _NO_PREFERENCE.fullmatch("@media (prefers-reduced-motion: no-preference), print")
    # An unclosed url() followed by strings must not backtrack exponentially.
    assert _declarations(".a { b: url(" + '"a"' * 40 + "; }")


def test_timeline_edge_stays_under_the_clips() -> None:
    """The stage edge falloff (#387) darkens only the lane floor. At an equal
    z, tree order decides paint order, so TimelineView renders the edges after
    the scroller (TimelineView.test.tsx checks that) and they paint over the
    z-auto lane rows and marker lane. Clips and markers stack on --z-clip,
    above them, so text there keeps its contrast; the edges never take a
    pointer."""
    z: dict[str, int] = {}
    for d in _file_declarations(_TOKENS_CSS):
        if d.prop.startswith("--z-"):
            assert re.fullmatch(r"-?\d+", d.value), f"{d.prop}: {d.value} is not an integer"
            z[d.prop] = int(d.value)
    edge = z.pop("--z-timeline-edge")
    assert edge < min(z.values())
    timeline = _file_declarations(_PARTIALS_DIR / "timeline.css")
    for layer in (".lane-inner", ".clipping-marker"):
        assert ("z-index", "var(--z-clip)") in {
            (d.prop, d.value) for d in timeline if d.preludes == (layer,)
        }, layer
    assert ("z-index", "var(--z-timeline-chrome)") in {
        (d.prop, d.value) for d in timeline if d.preludes == (".marker-lane",)
    }
    edges = {
        (d.prop, d.value)
        for d in _file_declarations(_PARTIALS_DIR / "stage.css")
        if d.preludes == (".timeline-edge",)
    }
    assert {("z-index", "var(--z-timeline-edge)"), ("pointer-events", "none")} <= edges


def test_timeline_partials_use_z_roles_for_positive_layers() -> None:
    """Timeline partials keep positive stacking values in the shared role registry."""
    timeline_partials = (
        "timeline.css",
        "layout.css",
        "panels.css",
        "ingest.css",
        "command-palette.css",
    )
    z_roles = {
        d.prop: d.value for d in _file_declarations(_TOKENS_CSS) if d.prop.startswith("--z-")
    }
    for name in timeline_partials:
        for declaration in _file_declarations(_PARTIALS_DIR / name):
            if declaration.prop != "z-index" or declaration.value in {"0", "auto"}:
                continue
            match = re.fullmatch(r"var\((--z-[\w-]+)\)", declaration.value)
            assert match is not None, f"{name}:{declaration.line}: {declaration.value}"
            assert match.group(1) in z_roles, f"{name}:{declaration.line}: missing {match.group(1)}"


def test_bottom_sheet_header_stays_pinned_while_the_keyboard_is_up() -> None:
    """#1362: the non-compact half sheet scrolls as a whole, so its header
    would scroll away with the body and take Close with it. With the software
    keyboard up (html[data-keyboard=open]) the chrome sticks to the sheet's top
    on the overlay surface, and a focused field keeps a token margin above the
    keyboard."""
    declared = {
        (d.preludes[-1], d.prop, d.value)
        for d in _file_declarations(_PARTIALS_DIR / "bottom-sheet.css")
    }
    chrome = 'html[data-keyboard="open"] .bottom-sheet .bottom-sheet-chrome'
    for prop, value in (
        ("position", "sticky"),
        ("top", "0"),
        ("z-index", "var(--z-local-chrome)"),
        ("background", "var(--color-bg-overlay)"),
    ):
        assert (chrome, prop, value) in declared, (prop, value)
    assert (
        'html[data-keyboard="open"] .bottom-sheet :is(input, select, textarea)',
        "scroll-margin-block-end",
        "var(--space-3)",
    ) in declared


def test_track_mute_states_keep_their_paint_on_hover() -> None:
    """The M chip's saved, listen and implied states paint their own colours;
    the generic hover wash would grey them out, so it must skip each one."""
    wash = [
        d
        for d in _file_declarations(_PARTIALS_DIR / "ui.css")
        if d.prop == "background"
        and d.value == "var(--color-hover)"
        and d.preludes[-1].startswith(".ui-control:hover:not(")
    ]
    assert len(wash) == 1
    for state in (".trk-btn.mute,", ".trk-btn.mute-implied,", ".trk-btn.solo"):
        assert state in wash[0].preludes[-1], state


def test_wide_and_adjacent_controls_press_in_place() -> None:
    """A press scale moves a control's hit edge, so a press near it can
    release outside and lose the click. Menu rows (in a panel or not)
    and segments keep a colour-only press."""
    press = [
        d
        for d in _file_declarations(_PARTIALS_DIR / "ui.css")
        if d.prop == "transform" and "scale(" in d.value and ".ui-control:active" in d.preludes[-1]
    ]
    assert len(press) == 1
    for excluded in (
        ".ui-menu-panel *",
        '[role^="menuitem"]',
        ".ui-segmented > *",
    ):
        assert excluded in press[0].preludes[-1], excluded


_FIELD_SELECTOR = re.compile(
    r"(?<![\w-])(?:input|select|textarea)\b|(?:-input|-select|-textarea)(?=$|[:.\[#])"
)
_FIELD_MIN_TOKEN = "--font-size-field-min"
_FIELD_SIZE_TOKEN = re.compile(r"var\(--font-size-(?:field(?:-small|-current)?|review|heading)\)")
_NOT_FIELDS = frozenset({".pipeline-step-select"})


def _selector_targets_field(selector: str) -> bool:
    for part in selector.split(","):
        compound = re.split(r"[\s>+~]+", part.strip())[-1]
        if compound not in _NOT_FIELDS and _FIELD_SELECTOR.search(compound):
            return True
    return False


def _rem(value: str) -> float:
    match = re.fullmatch(r"(\d*\.?\d+)rem", value.strip())
    assert match, f"not a rem length: {value!r}"
    return float(match.group(1))


def test_coarse_pointer_field_floor_is_at_least_one_rem() -> None:
    """iOS Safari zooms the page when a focused field is under 16px (#1354)."""
    floor = [d for d in _file_declarations(_TOKENS_CSS) if d.prop == _FIELD_MIN_TOKEN]
    assert [d.preludes for d in floor] == [(":root",), ("@media (pointer: coarse)", ":root")]
    assert _rem(floor[0].value) == 0
    assert _rem(floor[1].value) >= 1
    sizes = {
        d.prop: d.value
        for d in _file_declarations(_TOKENS_CSS)
        if d.prop.startswith("--font-size-field")
    }
    for name in ("--font-size-field", "--font-size-field-small", "--font-size-field-current"):
        assert re.fullmatch(rf"max\(\s*[^,]+,\s*var\({_FIELD_MIN_TOKEN}\)\s*\)", sizes[name]), name


def test_partial_field_font_sizes_honor_the_coarse_pointer_floor() -> None:
    offenders: list[str] = []
    for path in _partial_files():
        declarations = _file_declarations(path)
        for d in declarations:
            if d.prop not in {"font", "font-size"} or not d.preludes:
                continue
            if not _selector_targets_field(d.preludes[-1]):
                continue
            if d.prop == "font-size" and _FIELD_SIZE_TOKEN.fullmatch(d.value):
                continue
            if d.prop == "font" and d.value == "inherit":
                floored = any(
                    o.preludes == d.preludes
                    and o.prop == "font-size"
                    and _FIELD_SIZE_TOKEN.fullmatch(o.value)
                    for o in declarations
                )
                if floored:
                    continue
            offenders.append(
                f"{path.relative_to(ROOT)}:{d.line} {d.preludes[-1]} {d.prop}: {d.value}"
            )
    assert not offenders, "field font-size must be a --font-size-field token:\n" + "\n".join(
        offenders
    )


def test_field_selector_matcher() -> None:
    assert _selector_targets_field(".comment-compose textarea")
    assert _selector_targets_field(".a, .share-dialog-select")
    assert _selector_targets_field(".home-screen input:not([type='radio'])")
    assert not _selector_targets_field(".pipeline-step-select")
    assert not _selector_targets_field(".track-input-note-wrapper")
