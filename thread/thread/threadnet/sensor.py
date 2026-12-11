"""Modele capteur, injection de mesures invalides et validation."""

import json
import math
import random
import time

from .config import INJECT_INVALID_RATE, log


class SensorModel:
    RANGES = {
        "temperature": (-40.0, 60.0),
        "humidity": (0.0, 100.0),
        "pressure": (900.0, 1100.0),
        "battery": (0.0, 100.0),
    }

    def __init__(self, node_id: int, rng: random.Random):
        self.rng = rng
        self.node_id = node_id
        self.t0 = time.time()
        self.t = 18.0 + 2.0 * node_id + rng.uniform(-1.5, 1.5)
        self.h = 55.0 + rng.uniform(-8.0, 8.0)
        self.p = 1013.0 + rng.uniform(-5.0, 5.0)
        self.b = 92.0 - 1.2 * node_id

    def _walk(self, value: float, step: float, lo: float, hi: float) -> float:
        value += self.rng.uniform(-step, step)
        return max(lo, min(hi, value))

    def next_measure(self) -> dict:
        elapsed = time.time() - self.t0
        self.t = self._walk(self.t + 0.15 * math.sin(elapsed / 37.0),
                            0.35, *self.RANGES["temperature"])
        self.h = self._walk(self.h + 0.3 * math.cos(elapsed / 53.0),
                            0.8, *self.RANGES["humidity"])
        self.p = self._walk(self.p + 0.4 * math.sin(elapsed / 91.0),
                            0.5, *self.RANGES["pressure"])
        self.b = max(0.0, self.b - 0.008)  # decharge tres lente
        return {
            "node_id": self.node_id,
            "temperature": round(self.t, 1),
            "humidity": round(self.h, 1),
            "pressure": round(self.p, 1),
            "battery": round(self.b, 1),
        }

    def next_json(self) -> str:
        return json.dumps(self.next_measure(), separators=(",", ":"))


def make_invalid(m: dict) -> dict:
    """Copie de m avec un des 4 champs pousse hors plage (demo de rejet)."""
    out = dict(m)
    key = random.choice(list(SensorModel.RANGES))
    lo, hi = SensorModel.RANGES[key]
    out[key] = hi + 10.0 if out[key] - lo < hi - out[key] else lo - 10.0
    return out


# Compteurs du routeur de bordure (modele commun, exigence sujet : rejet
# journalise et comptabilise). received = mesures recues par le maillage,
# rejected = hors plage ou illisibles, duplicates = POST reemis deja recus.
STATS = {"received": 0, "rejected": 0, "duplicates": 0}


def check_measure(node_ref: str, m: dict) -> str | None:
    """Valide, compte, journalise un rejet. Retourne le motif ou None."""
    STATS["received"] += 1
    rej = validate_measure(m)
    if rej:
        STATS["rejected"] += 1
        log(f"WARNING: mesure rejetee noeud={node_ref} ({rej}) mesure={m}")
    return rej


def validate_measure(m: dict) -> str | None:
    """Retourne None si valide, sinon le motif de rejet."""
    if not isinstance(m, dict):
        return "payload non objet JSON"
    for key in ("temperature", "humidity", "pressure", "battery"):
        if key not in m:
            return f"mesure absente: {key}"
        v = m[key]
        lo, hi = SensorModel.RANGES[key]
        if not isinstance(v, (int, float)) or not (lo <= v <= hi):
            return f"{key} hors plage: {v}"
    return None
