"""
Names that do not replace each other.
"""


def unique_names(names: list[str]) -> list[str]:
    """Add _2, _3, ... to each name that an earlier one already uses."""
    unique: list[str] = []
    for name in names:
        candidate = name
        number = 2
        while candidate in unique or (candidate != name and candidate in names):
            candidate = f"{name}_{number}"
            number += 1
        unique.append(candidate)
    return unique
