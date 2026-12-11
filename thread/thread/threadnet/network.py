"""Montage du reseau : dataset, demarrage des noeuds, attente des etats."""

import os
import time

from .config import (
    DATASET_FILE,
    NODE_DEFS,
    POLL_INTERVAL_S,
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
    n = Node(defn["id"], defn["bin"])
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


def parse_ipaddr(lines: list[str]) -> dict:
    ml_eid = []
    for addr in lines:
        if not addr:
            continue
        if addr.startswith("fe80:"):
            continue
        if "0:ff:fe00:" in addr:
            continue  # rloc / aloc
        ml_eid.append(addr)
    return {"ml_eid": ml_eid}
