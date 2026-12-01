from typing_extensions import TypedDict


class ReviewMp3Encoded(TypedDict):
    mp3_relpath: str | None
    path: str


class ReviewObjectStoreUploaded(TypedDict):
    object_store_key: str
    object_store_uploaded_at: str


class ReviewCleared(TypedDict):
    cleared: bool
