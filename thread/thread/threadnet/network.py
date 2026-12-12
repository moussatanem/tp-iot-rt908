"""Demarrage d'un noeud dans le reseau Thread : dataset, rattachement, adresses."""

import ipaddress
import time

from .config import OMR_PREFIX, STATE_TIMEOUT_S, log
from .node import Node

ETATS_RATTACHES = ("leader", "router", "child")


def commande(n: Node, texte: str) -> list[str]:
    """Commande CLI qui doit reussir ; rend ses lignes de sortie."""
    out, st = n.cmd(texte)
    if st != "Done":
        raise RuntimeError(f"noeud {n.id}: {texte} -> {st}")
    return out


def demarrer_thread(n: Node, dataset_hex: str, mode: str | None = None) -> None:
    """Pose le dataset du reseau et demarre la pile Thread du noeud.

    mode : mode MLE a poser avant le rattachement (« - » pour l'objet endormi).
    Le changer une fois rattache detacherait le noeud.
    """
    commande(n, f"dataset set active {dataset_hex}")
    commande(n, "ifconfig up")
    if mode is not None and n.query("mode") != mode:
        commande(n, f"mode {mode}")
    commande(n, "thread start")


def attendre_rattachement(n: Node, timeout_s: float = STATE_TIMEOUT_S) -> str:
    """Attend que le noeud soit rattache au maillage ; rend son role."""
    fin = time.monotonic() + timeout_s
    etat = ""
    while time.monotonic() < fin:
        if not n.is_alive():
            raise RuntimeError(f"noeud {n.id}: processus mort")
        etat = n.query("state")
        if etat in ETATS_RATTACHES:
            return etat
        time.sleep(2)
    raise RuntimeError(f"noeud {n.id}: pas rattache au reseau ({etat})")


def ml_eid_of(n: Node) -> str:
    """ML-EID du noeud : adresse mesh-local stable, identifiant du capteur."""
    eid = n.query("ipaddr mleid").strip()
    if not eid:
        raise RuntimeError(f"noeud {n.id}: ML-EID introuvable")
    return str(ipaddress.ip_address(eid))


def omr_of(n: Node) -> str | None:
    """Adresse du noeud dans le prefixe OMR (SLAAC), ou None s'il n'en a pas encore."""
    reseau = ipaddress.ip_network(OMR_PREFIX)
    out, st = n.cmd("ipaddr")
    if st != "Done":
        return None
    for ligne in out:
        try:
            adresse = ipaddress.ip_address(ligne.strip())
        except ValueError:
            continue
        if adresse in reseau:
            return str(adresse)
    return None


def attendre_omr(n: Node, timeout_s: float = 120) -> str:
    """Attend l'adresse OMR du noeud (donnees reseau recues, SLAAC)."""
    fin = time.monotonic() + timeout_s
    while time.monotonic() < fin:
        adresse = omr_of(n)
        if adresse:
            return adresse
        time.sleep(2)
    raise RuntimeError(f"noeud {n.id}: pas d'adresse OMR")


def setup_border_router(br: Node) -> None:
    """Le routeur de bordure annonce le prefixe OMR dans les donnees reseau.

    Le Leader diffuse ensuite les donnees reseau a tout le maillage : chaque
    noeud se donne une adresse dans ce prefixe (SLAAC) et sait que le trafic
    hors maillage passe par le routeur de bordure (drapeau r). Le prefixe est
    garde dans le flash du noeud ; on ne l'ajoute que s'il manque.
    """
    out, _ = br.cmd("prefix")
    if not any(l.startswith(OMR_PREFIX.split("/")[0].rstrip(":")) for l in out):
        commande(br, f"prefix add {OMR_PREFIX} paros")
    commande(br, "netdata register")
    log(f"routeur de bordure: prefixe OMR {OMR_PREFIX} annonce dans les donnees reseau")
