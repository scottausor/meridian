"""Netback, laid-in cost and arbitrage (NETBACK / ARB).

The core identity, all in USD per tonne:

    laid-in (CFR destination) = FOB origin + freight + insurance + discharge
    netback (FOB origin)      = CFR destination - freight - insurance - discharge

and the arb on any lane is the destination's own market price minus the
laid-in cost of bringing tonnes there. Positive means the lane pays.

Freight comes from `config/freight.yaml`, which you maintain by hand -
no free feed publishes Baltic route rates. Every result carries the
matrix's `as_of` date so a netback computed off a three-week-old
Capesize mark is visibly stale rather than quietly wrong.
"""
from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from ..core.config import load_yaml
from ..core.symbols import INSTRUMENTS_BY_KEY
from ..core.units import cv_adjust


@dataclass(frozen=True)
class Route:
    origin: str
    destination: str
    vessel: str
    rate: float


class FreightMatrix:
    """The user-maintained freight book from `config/freight.yaml`."""

    def __init__(self, payload: dict | None = None):
        payload = payload if payload is not None else load_yaml("freight")
        self.meta = payload.get("meta", {})
        self.vessels = payload.get("vessels", {})
        self.ports = payload.get("ports", {})
        self.costs = payload.get("costs", {})
        self.routes = [Route(**r) for r in payload.get("routes", [])]

    @property
    def as_of(self):
        return self.meta.get("as_of")

    @property
    def is_stale(self) -> bool:
        """True once the matrix is more than 14 days old."""
        if self.as_of is None:
            return True
        age = pd.Timestamp.today().normalize() - pd.Timestamp(self.as_of)
        return age > pd.Timedelta(days=14)

    def rate(self, origin: str, destination: str,
             vessel: str | None = None) -> Route | None:
        """Cheapest matching route, or the named vessel if given."""
        matches = [r for r in self.routes
                   if r.origin == origin and r.destination == destination
                   and (vessel is None or r.vessel == vessel)]
        return min(matches, key=lambda r: r.rate) if matches else None

    def destinations_from(self, origin: str) -> list[str]:
        return sorted({r.destination for r in self.routes if r.origin == origin})

    def origins_to(self, destination: str) -> list[str]:
        return sorted({r.origin for r in self.routes if r.destination == destination})

    def index_for_port(self, port: str) -> str | None:
        return (self.ports.get(port) or {}).get("index")

    def cv_for_port(self, port: str, default: float = 6000.0) -> float:
        return (self.ports.get(port) or {}).get("cv_kcal_nar") or default

    def to_frame(self) -> pd.DataFrame:
        return pd.DataFrame([r.__dict__ for r in self.routes])


def laid_in_cost(fob_price: float, route: Route, matrix: FreightMatrix,
                  target_cv: float | None = None,
                  origin_cv: float = 6000.0) -> dict:
    """Delivered cost of moving one tonne from origin to destination."""
    insurance_pct = float(matrix.costs.get("insurance_pct", 0.0))
    discharge = float(matrix.costs.get("discharge_usd_t", 0.0))

    insurance = fob_price * insurance_pct / 100.0
    delivered = fob_price + route.rate + insurance + discharge

    result = {
        "origin": route.origin,
        "destination": route.destination,
        "vessel": route.vessel,
        "fob": fob_price,
        "freight": route.rate,
        "insurance": insurance,
        "discharge": discharge,
        "laid_in": delivered,
        "as_of": matrix.as_of,
        "stale": matrix.is_stale,
    }
    if target_cv is not None and target_cv != origin_cv:
        result["laid_in_cv_adj"] = cv_adjust(delivered, origin_cv, target_cv)
        result["target_cv"] = target_cv
    return result


def netback(delivered_price: float, route: Route, matrix: FreightMatrix) -> dict:
    """FOB value at origin implied by a delivered price at destination.

    Insurance is a percentage of the *FOB* value, so backing it out is a
    division rather than a subtraction - otherwise the netback is wrong
    by insurance charged on the freight leg.
    """
    insurance_pct = float(matrix.costs.get("insurance_pct", 0.0))
    discharge = float(matrix.costs.get("discharge_usd_t", 0.0))

    net_of_freight = delivered_price - route.rate - discharge
    implied_fob = net_of_freight / (1.0 + insurance_pct / 100.0)

    return {
        "origin": route.origin,
        "destination": route.destination,
        "vessel": route.vessel,
        "delivered": delivered_price,
        "freight": route.rate,
        "insurance": net_of_freight - implied_fob,
        "discharge": discharge,
        "netback_fob": implied_fob,
        "as_of": matrix.as_of,
        "stale": matrix.is_stale,
    }


def lane_arb(origin_fob: float, destination_price: float, route: Route,
              matrix: FreightMatrix, origin_cv: float = 6000.0,
              destination_cv: float = 6000.0) -> dict:
    """Is it worth loading at origin and selling at destination?

    Both sides are put on the destination's calorific basis before they
    are compared, so a 5,500 kcal origin cargo is not measured against a
    6,000 kcal delivered index.
    """
    laid_in = laid_in_cost(origin_fob, route, matrix,
                           target_cv=destination_cv, origin_cv=origin_cv)
    delivered_cost = laid_in.get("laid_in_cv_adj", laid_in["laid_in"])
    net = netback(destination_price, route, matrix)

    arb_value = destination_price - delivered_cost
    return {
        **laid_in,
        "destination_price": destination_price,
        "laid_in_effective": delivered_cost,
        "arb": arb_value,
        "arb_pct": 100.0 * arb_value / destination_price if destination_price else None,
        "netback_fob": net["netback_fob"],
        "netback_vs_fob": net["netback_fob"] - origin_fob,
        "open": arb_value > 0,
    }


def netback_table(prices: dict[str, float], origin: str,
                   matrix: FreightMatrix | None = None,
                   origin_cv: float = 6000.0) -> pd.DataFrame:
    """Every lane out of one loading port, priced off a FOB mark.

    `prices` maps instrument keys to current prices, e.g.
    {"API4": 96.20, "API2": 105.40}. Destinations whose index is not in
    `prices` still show a laid-in cost; only the arb column is blank.
    """
    matrix = matrix or FreightMatrix()
    fob = None
    origin_index = matrix.index_for_port(origin)
    if origin_index and origin_index in prices:
        fob = prices[origin_index]
    if fob is None:
        return pd.DataFrame()

    rows = []
    for destination in matrix.destinations_from(origin):
        route = matrix.rate(origin, destination)
        if route is None:
            continue
        destination_cv = matrix.cv_for_port(destination)
        dest_index = matrix.index_for_port(destination)
        dest_price = prices.get(dest_index) if dest_index else None

        if dest_price is not None:
            row = lane_arb(fob, dest_price, route, matrix,
                           origin_cv=origin_cv, destination_cv=destination_cv)
        else:
            row = laid_in_cost(fob, route, matrix,
                               target_cv=destination_cv, origin_cv=origin_cv)
            row.update({"destination_price": None, "arb": None, "open": None,
                        "netback_fob": None, "netback_vs_fob": None,
                        "laid_in_effective": row.get("laid_in_cv_adj", row["laid_in"])})
        row["destination_index"] = dest_index
        rows.append(row)

    columns = ["destination", "vessel", "freight", "fob", "laid_in_effective",
               "destination_index", "destination_price", "arb", "netback_fob",
               "netback_vs_fob", "open", "as_of", "stale"]
    frame = pd.DataFrame(rows)
    return frame[[c for c in columns if c in frame.columns]]


def reverse_netback_table(prices: dict[str, float], destination: str,
                           matrix: FreightMatrix | None = None) -> pd.DataFrame:
    """What every origin nets back from one delivered market.

    The Atlantic question in table form: with API2 at CIF ARA, what is
    Richards Bay worth, and what is Bolivar worth?
    """
    matrix = matrix or FreightMatrix()
    dest_index = matrix.index_for_port(destination)
    if not dest_index or dest_index not in prices:
        return pd.DataFrame()
    delivered = prices[dest_index]

    rows = []
    for origin in matrix.origins_to(destination):
        route = matrix.rate(origin, destination)
        if route is None:
            continue
        row = netback(delivered, route, matrix)
        origin_index = matrix.index_for_port(origin)
        row["origin_index"] = origin_index
        row["origin_price"] = prices.get(origin_index) if origin_index else None
        row["vs_market"] = (row["netback_fob"] - row["origin_price"]
                            if row["origin_price"] is not None else None)
        rows.append(row)

    columns = ["origin", "vessel", "freight", "delivered", "netback_fob",
               "origin_index", "origin_price", "vs_market", "as_of", "stale"]
    frame = pd.DataFrame(rows)
    return frame[[c for c in columns if c in frame.columns]]
