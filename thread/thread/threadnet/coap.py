"""Reponse a un GET /sensor, vue par l'hote du routeur de bordure.

Le client CoAP des interrogations est sur l'hote Linux du routeur de bordure
(aiocoap, hote.py) : le GET sort par wpan0, le routeur de bordure le route dans
le maillage jusqu'a l'adresse OMR du capteur. Ici, on lit et on valide la
reponse avant de la transmettre a la plateforme.
"""

import json

from .config import log
from .sensor import validate_measure


def lire_reponse(kind: str, data) -> tuple[bool, str]:
    """Resultat d'un GET de l'hote -> (succes, JSON de la mesure ou motif)."""
    if kind != "response":
        return False, str(data)
    try:
        measure = json.loads(data.decode("utf-8"))
    except Exception as exc:
        return False, f"payload non decodable: {exc}"
    rej = validate_measure(measure)
    if rej:
        log(f"WARNING: reponse GET rejetee ({rej}) mesure={measure}")
        return False, f"JSON invalide ({rej}): {measure}"
    return True, json.dumps(measure)
