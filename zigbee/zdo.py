"""
Couche ZDO : association d'un nœud au coordinateur.

ASSOC_REQ (cluster 0x0000) : envoyée par le nœud avec src_nwk = 0xFFFF, payload vide.
ASSOC_RSP (cluster 0x8000) : payload = statut (1 octet) + NWK attribuée (2 octets).
"""

import random
import struct

ASSOC_REQ = 0x0000
ASSOC_RSP = 0x8000

STATUT_OK = 0x00
STATUT_PLEIN = 0x01  # plus d'adresse NWK libre

NWK_MIN = 0x0001
NWK_MAX = 0xFFF7  # au-dessus : adresses réservées (broadcast)

RSP_FORMAT = ">BH"


def assoc_req():
    """Payload de la demande d'association (l'IEEE est déjà dans l'en-tête)."""
    return b""


def assoc_rsp(statut, nwk):
    return struct.pack(RSP_FORMAT, statut, nwk)


def lire_assoc_rsp(payload):
    """Renvoie (statut, nwk)."""
    if len(payload) != struct.calcsize(RSP_FORMAT):
        raise ValueError(f"réponse d'association invalide : {len(payload)} octets")
    return struct.unpack(RSP_FORMAT, payload)


def choisir_nwk(utilisees):
    """Choisit une adresse NWK libre au hasard, ou None si tout est pris."""
    if len(utilisees) >= NWK_MAX - NWK_MIN + 1:
        return None
    nwk = random.randint(NWK_MIN, NWK_MAX)
    while nwk in utilisees:
        nwk = random.randint(NWK_MIN, NWK_MAX)
    return nwk
