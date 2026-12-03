from typing_extensions import TypedDict


class UnsavedFields(TypedDict):
    unlanded_take: bool
    unlanded_takes: int
    unlanded_saving: int
    unlanded_stalled: int
    land_first_possible: bool
