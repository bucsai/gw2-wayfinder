"""Replaces account, character and guild names with aliases before text reaches the model."""

import re
import string
from collections.abc import Callable

KEY_PATTERN = re.compile(r"[0-9A-F]{8}(?:-[0-9A-F]{4}){3}-[0-9A-F]{20}(?:-[0-9A-F]{4}){3}-[0-9A-F]{12}", re.I)
UUID_PATTERN = re.compile(r"[0-9A-F]{8}(?:-[0-9A-F]{4}){3}-[0-9A-F]{12}", re.I)


def _letters(n: int) -> str:
    """0 -> A, 25 -> Z, 26 -> AA."""
    result = ""
    n += 1
    while n:
        n, r = divmod(n - 1, 26)
        result = string.ascii_uppercase[r] + result
    return result


def _pattern(words) -> re.Pattern | None:
    words = sorted(words, key=len, reverse=True)
    if not words:
        return None
    return re.compile(r"(?<!\w)(" + "|".join(map(re.escape, words)) + r")(?!\w)", re.I)


class Pseudonymizer:
    def __init__(self, stored: dict[str, str] | None = None, name_hash: Callable[[str, str], str] | None = None):
        """stored: character and guild aliases kept for this user, by name_hash(kind, name).

        Stored names get their old alias, and new names never get one of them, so aliases don't shift between chats.
        """
        self.to_alias: dict[str, str] = {}
        self.to_real: dict[str, str] = {}
        self.stored = stored or {}
        self.name_hash = name_hash
        self.taken = set(self.stored.values())
        self.hashes: dict[str, str] = {}  # name hash -> alias, to be stored

    def alias(self, real: str, kind: str) -> str:
        """Return the alias for a real name. kind is "account", "character" or "guild"."""
        key = real.lower()
        if key not in self.to_alias:
            name_hash = self.name_hash(kind, real) if self.name_hash and kind != "account" else None
            alias = self.stored.get(name_hash) if name_hash else None
            n = 0
            while alias is None:
                candidate = f"Account_{n + 1}" if kind == "account" else f"{kind.title()}_{_letters(n)}"
                if candidate not in self.taken:
                    alias = candidate
                n += 1
            self.taken.add(alias)
            if name_hash:
                self.hashes[name_hash] = alias
            self.to_alias[key] = alias
            self.to_real[alias] = real
            if kind == "account":
                # Also hide the name without the ".1234" suffix.
                bare = real.rsplit(".", 1)[0].lower()
                if len(bare) >= 3:
                    self.to_alias.setdefault(bare, alias)
        return self.to_alias[key]

    def real(self, alias: str) -> str | None:
        return self.to_real.get(alias.strip())

    def scrub(self, text: str) -> str:
        """Replace keys, UUIDs and known real names with aliases."""
        text = KEY_PATTERN.sub("[redacted]", text)
        text = UUID_PATTERN.sub("[id]", text)
        pattern = _pattern(self.to_alias)
        return pattern.sub(lambda m: self.to_alias[m.group(1).lower()], text) if pattern else text

    def restore(self, text: str) -> str:
        """Replace aliases with real names, for text shown to the user."""
        pattern = _pattern(self.to_real)
        if not pattern:
            return text
        return pattern.sub(lambda m: self.to_real.get(m.group(1), m.group(1)), text)
