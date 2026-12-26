def size_text(value: int) -> str:
    """A byte count as ``12.3 KB``, ``MB`` or ``GB``."""
    amount, unit = value / 1024, "KB"
    for bigger in ("MB", "GB"):
        if round(amount, 1) < 1024:
            break
        amount, unit = amount / 1024, bigger
    return f"{amount:.1f} {unit}"
