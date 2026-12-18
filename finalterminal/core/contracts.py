"""Contract specifications, loaded from `config/specs.yaml`.

Lot sizes and tick values live in YAML rather than in code so they can be
corrected against the exchange without a code change. Every entry carries
a `verified` flag; the DES screen marks unverified specs so a number that
was typed from memory is never mistaken for an exchange-confirmed one.
"""
from dataclasses import dataclass

from .config import load_yaml


@dataclass(frozen=True)
class ContractSpec:
    key: str
    exchange: str
    contract_code: str
    description: str
    lot_size: float             # units of `lot_unit` per lot
    lot_unit: str
    currency: str
    tick_size: float            # price increment
    settlement: str
    listing: str
    cv_kcal_nar: float | None = None
    verified: bool = False

    @property
    def tick_value(self) -> float:
        """Cash value of one tick per lot."""
        return self.tick_size * self.lot_size

    @property
    def notional_per_lot(self) -> float:
        """Placeholder helper - multiply by price to get lot notional."""
        return self.lot_size


def load_specs() -> dict[str, ContractSpec]:
    raw = load_yaml("specs").get("contracts", {})
    return {
        key: ContractSpec(key=key, **payload)
        for key, payload in raw.items()
    }


_CACHE: dict[str, ContractSpec] | None = None


def contract_spec(key: str) -> ContractSpec | None:
    global _CACHE
    if _CACHE is None:
        _CACHE = load_specs()
    return _CACHE.get(key.upper())
