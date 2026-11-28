"""Destination profiles and per-name checks. Pure functions: no filesystem access.

The limits and reserved names below come from background knowledge. Verify them
against current vendor documentation before relying on them for client work.
"""

import unicodedata
from dataclasses import dataclass

NAME_LIMIT = 255
INVALID_CHARACTERS = frozenset('<>:"/\\|?*')
CONTROL_CHARACTERS = frozenset(map(chr, range(32)))
_PORT_DIGITS = "123456789\u00b9\u00b2\u00b3"
WINDOWS_RESERVED = frozenset(
    ["CON", "PRN", "AUX", "NUL"]
    + [port + digit for port in ("COM", "LPT") for digit in _PORT_DIGITS]
)


@dataclass(frozen=True)
class Profile:
    name: str
    max_path: int  # full destination path, in UTF-16 units
    reserved: frozenset[str]
    forbids_leading_space: bool = False
    limits_utf8_bytes: bool = False
    forbids_sharepoint_names: bool = False


PROFILES: dict[str, Profile] = {
    profile.name: profile
    for profile in (
        Profile("windows", 259, WINDOWS_RESERVED),
        Profile(
            "sharepoint",
            400,
            WINDOWS_RESERVED | {"COM0", "LPT0"},
            forbids_leading_space=True,
            forbids_sharepoint_names=True,
        ),
        Profile(
            "portable",
            259,
            WINDOWS_RESERVED,
            forbids_leading_space=True,
            limits_utf8_bytes=True,
        ),
    )
}

RULE_TITLES: dict[str, str] = {
    "PP001": "Forbidden character",
    "PP002": "Control character",
    "PP003": "Trailing dot or space",
    "PP004": "Leading space",
    "PP005": "Reserved device name",
    "PP006": "Name too long",
    "PP007": "Destination path too long",
    "PP008": "Sibling name collision",
    "PP009": "Name blocked by SharePoint",
    "PP010": "Unpaired surrogate",
}

# Names with these findings are never renamed automatically.
UNRENAMABLE = frozenset({"PP009", "PP010"})


def collision_key(name: str) -> str:
    """Approximate how a case- and normalization-insensitive destination compares names."""
    return unicodedata.normalize("NFC", name).lower()


def utf16_length(text: str) -> int:
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def has_surrogate(name: str) -> bool:
    return any("\ud800" <= char <= "\udfff" for char in name)


def fits(name: str, profile: Profile) -> bool:
    """True when a single name is within the profile's length limits."""
    if utf16_length(name) > NAME_LIMIT:
        return False
    return not profile.limits_utf8_bytes or len(name.encode("utf-8", "surrogatepass")) <= NAME_LIMIT


def reserved_base(name: str, profile: Profile) -> str | None:
    """Return the part of the name that is a reserved device name, if it is one."""
    base = name.split(".", 1)[0].rstrip(" ")
    return base if base.upper() in profile.reserved else None


def check_name(name: str, profile: Profile) -> list[tuple[str, str]]:
    """Return (rule code, detail) for every per-name rule that the name breaks."""
    problems: list[tuple[str, str]] = []
    if invalid := sorted(INVALID_CHARACTERS.intersection(name)):
        problems.append(("PP001", "forbidden character(s): " + " ".join(invalid)))
    if control := sorted(CONTROL_CHARACTERS.intersection(name)):
        codes = ", ".join(f"U+{ord(char):04X}" for char in control)
        problems.append(("PP002", "control character(s): " + codes))
    if name.endswith((".", " ")):
        problems.append(("PP003", "name ends with a dot or space"))
    if profile.forbids_leading_space and name.startswith(" "):
        problems.append(("PP004", "name starts with a space"))
    if (base := reserved_base(name, profile)) is not None:
        problems.append(("PP005", f"reserved device name: {base}"))
    if not fits(name, profile):
        unit = "UTF-16 units or UTF-8 bytes" if profile.limits_utf8_bytes else "UTF-16 units"
        problems.append(("PP006", f"name is longer than {NAME_LIMIT} {unit}"))
    if profile.forbids_sharepoint_names:
        lowered = name.lower()
        if lowered in (".lock", "desktop.ini") or lowered.startswith("~$") or "_vti_" in lowered:
            problems.append(("PP009", "name is blocked by SharePoint; rename it by hand"))
    if has_surrogate(name):
        problems.append(("PP010", "name holds undecodable data; rename it by hand"))
    return problems
