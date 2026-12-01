from typing_extensions import TypedDict


class ObjectStoreUploaded(TypedDict):
    object_store_prefix: str


class ProxyCleared(TypedDict):
    cleared: bool
