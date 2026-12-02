from typing_extensions import TypedDict


class TranscriptVocabularyView(TypedDict):
    terms: list[str]
    guest_names: list[str]
    show_title: str | None
    prompt_limit: int | None
    prompt_primer: str
    revision: str | None
    needs_retranscription: bool
    edited_tracks: list[str]
