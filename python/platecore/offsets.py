"""offsets.cfg: hex values, one `key value` per line, optional alt candidates.

A value may be a comma-separated list. `candidates()` returns every value for a
key in file order, so the caller can pick the one that validates against the
live process instead of trusting a single frozen number.
"""

from __future__ import annotations


class Offsets:
    def __init__(self, path: str):
        self.path = path
        self.values: dict[str, int] = {}
        self.multi: dict[str, list[int]] = {}
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                line = line.split("#", 1)[0].strip()
                if not line:
                    continue
                parts = line.split(None, 1)
                if len(parts) < 2:
                    continue
                key, raw = parts[0], parts[1].strip()
                found = []
                for token in raw.replace(",", " ").split():
                    try:
                        found.append(int(token, 16))
                    except ValueError:
                        continue
                if not found:
                    continue
                self.multi[key] = found
                self.values[key] = found[0]

    def __getattr__(self, name: str) -> int:
        try:
            return self.values[name]
        except KeyError:
            raise AttributeError(f"offsets.cfg has no {name}") from None

    def get(self, name: str, default: int = 0) -> int:
        return self.values.get(name, default)

    def candidates(self, name: str) -> list[int]:
        return self.multi.get(name, [])

    def optional(self, name: str) -> int:
        """A feature field: 0 means the feature switches itself off."""
        return self.values.get(name, 0)

    def __contains__(self, name: str) -> bool:
        return name in self.values
