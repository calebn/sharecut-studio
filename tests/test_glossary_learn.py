from __future__ import annotations

import pytest

from podcast_mcp.edits.glossary_learn import (
    COMMON_ENGLISH_WORDS,
    LEARNED_LIST_LIMIT,
    judge,
    learned_id,
)
from podcast_mcp.project.transcript_context import (
    GLOSSARY_TEXT_MAX_CHARS,
    LearnedReplacement,
    ReplacementRule,
    TranscriptContext,
    replacement_match_key,
)


def _learned(match: str, replace: str, match_type: str = "word") -> LearnedReplacement:
    key = replacement_match_key(match)
    return LearnedReplacement(learned_id(key, replace), match, replace, match_type, "2026-01-01")


@pytest.mark.parametrize(
    ("heard", "corrected", "match", "replace", "match_type"),
    [
        ("wazoo", "Wazzu", "wazoo", "Wazzu", "word"),
        ("pie torch is", "PyTorch is", "pie torch", "PyTorch", "homophone"),
        ("cube cuddle", "kubectl", "cube cuddle", "kubectl", "homophone"),
        ("in sight fear", "inciting fear", "in sight", "inciting", "homophone"),
        ("so wazoo, said", "so Wazzu, said", "wazoo", "Wazzu", "word"),
    ],
)
def test_accepted_pairs_are_trimmed_to_the_differing_span(
    heard, corrected, match, replace, match_type
) -> None:
    judgement = judge(heard, corrected, TranscriptContext())
    assert judgement.suggest is True
    assert judgement.reason is None
    assert (judgement.match, judgement.replace, judgement.match_type) == (
        match,
        replace,
        match_type,
    )


@pytest.mark.parametrize(
    ("heard", "corrected", "reason"),
    [
        ("wazoo", "wazoo", "unchanged"),
        ("wazoo  now", "wazoo now", "unchanged"),
        ("Wazoo", "wazoo.", "case_or_punctuation_only"),
        ("wazoo now", "Wazoo now.", "case_or_punctuation_only"),
        ("wazoo", "", "no_letters"),
        ("wazoo", "1234", "no_letters"),
        ("--", "dash", "no_letters"),
        ("a -- b", "a dash b", "no_letters"),
        ("one two three four five", "kubectl", "too_long"),
        ("wazoo", "w" * 101, "too_long"),
        ("Sam", "Sam Altman", "expands_itself"),
        ("kubectl", "kubectl apply", "expands_itself"),
        ("the", "Thea", "common_word"),
        ("their", "there", "common_word"),
        ("ab", "Abe", "common_word"),
        ("the big house", "Thebes", "common_word"),
        ("um", "Umm", "common_word"),
    ],
)
def test_one_refusal_per_reason(heard, corrected, reason) -> None:
    ctx = TranscriptContext(filler_tokens=["um"])
    judgement = judge(heard, corrected, ctx)
    assert judgement.suggest is False
    assert judgement.reason == reason


def test_preserved_token_refuses() -> None:
    ctx = TranscriptContext(preserve_tokens=["wazoo"])
    assert judge("Wazoo", "Wazzu", ctx).reason == "preserved"


def test_already_is_not_an_error_and_keeps_the_entry_id() -> None:
    ctx = TranscriptContext(learned_replacements=[_learned("wazoo", "Wazzu")])
    judgement = judge("Wazoo", "Wazzu", ctx)
    assert (judgement.suggest, judgement.already, judgement.reason) == (False, True, "already")
    assert judgement.id == ctx.learned_replacements[0].id


def test_hand_rule_with_the_same_replace_is_already() -> None:
    ctx = TranscriptContext(replacements=[ReplacementRule("wazoo", "Wazzu", "word")])
    assert judge("wazoo", "Wazzu", ctx).already is True


def test_hand_rule_with_another_replace_conflicts_and_names_it() -> None:
    ctx = TranscriptContext(replacements=[ReplacementRule("wazoo", "Wazoo", "word")])
    judgement = judge("wazoo", "Wazzu", ctx)
    assert judgement.reason == "conflict"
    assert judgement.existing is not None
    assert (judgement.existing.match, judgement.existing.replace) == ("wazoo", "Wazoo")
    assert judgement.existing.learned is False


def test_chain_and_cycle_conflict() -> None:
    ctx = TranscriptContext(learned_replacements=[_learned("wazoo", "Wazzu")])
    assert judge("Wazzu", "Waazoo", ctx).reason == "conflict"
    assert judge("wazza", "wazoo", ctx).reason == "conflict"


def test_non_english_skips_the_common_word_list_but_not_the_length_floor() -> None:
    ctx = TranscriptContext(languages=["de"])
    assert judge("house", "Haus", ctx).suggest is True
    assert judge("ein", "Eyn", ctx).reason == "common_word"
    assert judge("the", "Thea", TranscriptContext(languages=["en-US"])).reason == "common_word"


def test_list_full_is_the_last_check() -> None:
    rows = [_learned(f"word{i}", f"Word{i}x") for i in range(LEARNED_LIST_LIMIT)]
    ctx = TranscriptContext(learned_replacements=rows)
    assert judge("wazoo", "Wazzu", ctx).reason == "list_full"
    assert judge("word1", "Word1x", ctx).reason == "already"


def test_id_is_stable_and_ignores_case_and_punctuation_of_the_heard_side() -> None:
    first = judge("Wazoo,", "Wazzu", TranscriptContext())
    second = judge("wazoo", "Wazzu", TranscriptContext())
    assert first.id == second.id == learned_id("wazoo", "Wazzu")
    assert len(first.id) == 12
    assert judge("wazoo", "Wazu", TranscriptContext()).id != first.id


def test_common_words_exclude_the_accepted_examples() -> None:
    assert {"the", "their", "there", "sam"} & COMMON_ENGLISH_WORDS == {"the", "their", "there"}
    assert not {"pie", "torch", "wazoo", "kubectl", "inciting", "fear"} & COMMON_ENGLISH_WORDS


def test_hand_case_fix_rule_does_not_block_an_add_but_a_real_chain_does() -> None:
    fix = TranscriptContext(replacements=[ReplacementRule("github", "GitHub", "word")])
    assert judge("get hub", "GitHub", fix).suggest is True
    chain = TranscriptContext(replacements=[ReplacementRule("github", "Git Hub", "word")])
    assert judge("get hub", "GitHub", chain).reason == "conflict"


@pytest.mark.parametrize(
    ("heard", "corrected", "reason"),
    [
        ("it's", "its", "case_or_punctuation_only"),
        ("don't", "dont", "case_or_punctuation_only"),
        ("you're", "your", "common_word"),
        ("they're", "their", "common_word"),
    ],
)
def test_contractions_are_not_learnable(heard, corrected, reason) -> None:
    assert judge(heard, corrected, TranscriptContext(languages=["en"])).reason == reason


def test_cjk_single_tokens_count_characters_not_letters() -> None:
    ctx = TranscriptContext(languages=["ja"])
    assert judge("東京", "とうきょう", ctx).suggest is True
    assert judge("日", "火", ctx).reason == "common_word"


def test_multi_word_filler_guard_and_empty_heard_text() -> None:
    ctx = TranscriptContext(languages=["de"], filler_tokens=["sort of"])
    assert judge("sort of", "Sortov", ctx).reason == "common_word"
    assert judge("  ", "x", TranscriptContext()).reason == "no_letters"


def test_stored_pair_stays_already_when_a_later_check_would_refuse_it() -> None:
    row = _learned("the", "Thea")
    ctx = TranscriptContext(learned_replacements=[row])
    judgement = judge("the", "Thea", ctx)
    assert (judgement.suggest, judgement.reason) == (False, "already")
    assert judgement.existing is not None
    assert judgement.id == row.id
    assert judge("the", "Theo", ctx).reason == "common_word"


def test_stored_pair_stays_already_after_the_token_is_preserved() -> None:
    ctx = TranscriptContext(
        learned_replacements=[_learned("wazoo", "Wazzu")], preserve_tokens=["wazoo"]
    )
    assert judge("wazoo", "Wazzu", ctx).reason == "already"
    assert judge("wazoo", "Wazu", ctx).reason == "preserved"


def test_hand_rule_pair_is_already_before_the_common_word_check() -> None:
    ctx = TranscriptContext(replacements=[ReplacementRule("the", "Thea", "word")])
    assert judge("the", "Thea", ctx).reason == "already"


def test_input_over_the_bound_is_too_long_and_the_bound_itself_is_fine() -> None:
    ctx = TranscriptContext()
    pad = "p" * (GLOSSARY_TEXT_MAX_CHARS - len(" wazoo"))
    at_limit = judge(f"{pad} wazoo", f"{pad} Wazzu", ctx)
    assert (at_limit.suggest, at_limit.match, at_limit.replace) == (True, "wazoo", "Wazzu")
    over = judge(f"{pad}p wazoo", f"{pad}p Wazzu", ctx)
    assert (over.suggest, over.reason, over.match, over.replace) == (False, "too_long", "", "")
    assert judge("wazoo", "Wazzu " + "y" * GLOSSARY_TEXT_MAX_CHARS, ctx).reason == "too_long"
