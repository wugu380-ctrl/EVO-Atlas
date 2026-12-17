"""Vehicle parameters and alias lookup for in-memory snapshots."""
from __future__ import annotations

from dataclasses import dataclass
import math
import unicodedata

from trackdata import _archive


@dataclass(frozen=True)
class Preset:
    id: str
    name: str
    power: float
    power_unit: str
    torque_nm: float
    mass_kg: float
    top_kmh: float
    zero_to_100_s: float
    gears: int
    electric: bool
    race: bool


@dataclass(frozen=True)
class Car:
    id: str
    name: str
    brand: str
    year: int
    physics_name: str
    wheelbase_m: float
    steer_lock_deg: float
    steer_ratio: float
    rpm_limit: int
    mass_kg: float
    drive: str
    presets: tuple[Preset, ...]

    @property
    def lock_rad(self):
        # A first-order kinematic estimate, not the measured vJoy gain.
        return math.radians(self.steer_lock_deg / self.steer_ratio)

    @property
    def top_kmh(self):
        return min(p.top_kmh for p in self.presets)

    @property
    def gears(self):
        return min(p.gears for p in self.presets)

    @property
    def electric(self):
        return all(p.electric for p in self.presets)


def _key(text):
    return "".join(c for c in unicodedata.normalize("NFKD", text.casefold()) if c.isalnum())


def catalog() -> tuple[Car, ...]:
    """Nominal base cars, independent of which presets the player owns."""
    return _archive().cars[0]


def find(name: str) -> Car | None:
    """Resolve an exact ID, display name or physics name. No fuzzy fallback."""
    if not name:
        return None
    return _archive().cars[1].get(_key(name))
