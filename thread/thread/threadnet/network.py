"""Montage du reseau : dataset, demarrage des noeuds, attente des etats."""

import ipaddress
import os
import time

from .config import (
    DATASET_FILE,
    NODE_DEFS,
    OMR_PREFIX,
    POLL_INTERVAL_S,
    SED_NODE_ID,
    SED_POLLPERIOD_MS,
    STATE_TIMEOUT_S,
    log,
)
from .node import Node


def dataset_from_file() -> str | None:
    if os.path.exists(DATASET_FILE):
        with open(DATASET_FILE) as f:
            hexval = f.read().strip()
        return hexval or None
    return None


def boot_node(defn: dict, dataset_hex: str) -> Node:
    n = Node(defn["id"], defn["bin"], defn.get("rcp"))
    _, st = n.cmd(f"dataset set active {dataset_hex}")
    if st != "Done":
        raise RuntimeError(f"noeud {defn['id']}: dataset set active -> {st}")
    out, st = n.cmd("dataset active -x")
    if st != "Done" or not out or out[0].strip() != dataset_hex:
        raise RuntimeError(f"noeud {defn['id']}: dataset relu != injecte")
    _, st = n.cmd("ifconfig up")
    if st != "Done":
        raise RuntimeError(f"noeud {defn['id']}: ifconfig up -> {st}")
    _, st = n.cmd("thread start")
    if st != "Done":
        raise RuntimeError(f"noeud {defn['id']}: thread start -> {st}")
    if defn["id"] == SED_NODE_ID:
        # Le mode SED est garde dans le flash, pas la periode de poll : sans
        # cette ligne, le noeud relance releverait son parent toutes les 236 s
        # (defaut) et ne recevrait ni requete ni donnees reseau (prefixe OMR).
        _, st = n.cmd(f"pollperiod {SED_POLLPERIOD_MS}")
        if st != "Done":
            raise RuntimeError(f"noeud {defn['id']}: pollperiod -> {st}")
    return n


def wait_states(nodes: dict[int, Node]) -> dict[int, str]:
    deadline = time.monotonic() + STATE_TIMEOUT_S
    states: dict[int, str] = {}
    while time.monotonic() < deadline:
        states = {}
        for d in NODE_DEFS:
            n = nodes[d["id"]]
            if not n.is_alive():
                raise RuntimeError(f"noeud {d['id']}: processus mort")
            states[d["id"]] = n.query("state")
        ok = topology_ok(states)
        log("etats: " + ", ".join(f"n{d['id']}={states[d['id']]}" for d in NODE_DEFS))
        if ok:
            return states
        time.sleep(POLL_INTERVAL_S)
    raise RuntimeError(f"etats non atteints: {states}")


def topology_ok(states: dict[int, str]) -> bool:
    """Maillage pret : tous les noeuds rattaches a une seule partition.

    Un seul Leader ; les FTD sont Leader, routeurs ou encore enfants ; les MTD
    sont enfants. Deux choix de Thread ne sont pas imposes, car ce sont des
    comportements normaux du protocole :

    * le Leader est elu : apres une fusion de partitions, le routeur de la
      partition gagnante le devient (le noeud 2 au lieu du 1, par exemple) ;
    * un FTD se rattache d'abord comme enfant (REED) et ne devient routeur
      qu'apres un delai aleatoire (jusqu'a 120 s). Il recoit et emet deja du
      CoAP : le service n'a pas a l'attendre.
    """
    for d in NODE_DEFS:
        ftd = d["expected_state"] in ("leader", "router")
        attendu = ("leader", "router", "child") if ftd else (d["expected_state"],)
        if states[d["id"]] not in attendu:
            return False
    return sum(1 for e in states.values() if e == "leader") == 1


def ml_eid_of(n: Node) -> str:
    """ML-EID du noeud : adresse mesh-local stable, identifiant du capteur."""
    eid = n.query("ipaddr mleid").strip()
    if not eid:
        raise RuntimeError(f"noeud {n.id}: ML-EID introuvable")
    return eid


def omr_of(n: Node) -> str | None:
    """Adresse du noeud dans le prefixe OMR (SLAAC), ou None s'il n'en a pas encore."""
    reseau = ipaddress.ip_network(OMR_PREFIX)
    out, st = n.cmd("ipaddr")
    if st != "Done":
        return None
    for ligne in out:
        try:
            if ipaddress.ip_address(ligne.strip()) in reseau:
                return str(ipaddress.ip_address(ligne.strip()))
        except ValueError:
            continue
    return None


def setup_border_router(br: Node) -> None:
    """Le routeur de bordure annonce le prefixe OMR dans les donnees reseau.

    Le Leader diffuse ensuite les donnees reseau a tout le maillage : chaque
    noeud se donne une adresse dans ce prefixe (SLAAC) et sait que le trafic
    hors maillage passe par le routeur de bordure (drapeau r). Le prefixe est
    garde dans le flash du noeud ; on ne l'ajoute que s'il manque.
    """
    out, _ = br.cmd("prefix")
    if not any(l.startswith(OMR_PREFIX.split("/")[0].rstrip(":")) for l in out):
        _, st = br.cmd(f"prefix add {OMR_PREFIX} paros")
        if st != "Done":
            raise RuntimeError(f"routeur de bordure: prefix add -> {st}")
    _, st = br.cmd("netdata register")
    if st != "Done":
        raise RuntimeError(f"routeur de bordure: netdata register -> {st}")
    log(f"routeur de bordure: prefixe OMR {OMR_PREFIX} annonce dans les donnees reseau")


def wait_omr(nodes: dict[int, Node], ids, timeout_s: float = 90) -> dict[int, str]:
    """Attend que chaque noeud ait son adresse OMR (donnees reseau recues, SLAAC)."""
    fin = time.monotonic() + timeout_s
    adresses: dict[int, str] = {}
    while time.monotonic() < fin:
        for nid in ids:
            if nid not in adresses:
                a = omr_of(nodes[nid])
                if a:
                    adresses[nid] = a
        if len(adresses) == len(ids):
            return adresses
        time.sleep(2)
    manquants = [nid for nid in ids if nid not in adresses]
    raise RuntimeError(f"pas d'adresse OMR pour les noeuds {manquants}")
