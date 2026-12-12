"""Supervision des noeuds : un noeud mort est declare perdu, puis relance.

Scenario du sujet « arret d'un noeud : etat perdu, puis retour a l'etat en
ligne ». Les 4 noeuds sont des processus ot-cli dans le conteneur : si l'un
s'arrete (crash, kill), le pilote le voit, publie son statut offline, puis le
recree avec le meme dataset et le meme flash (dossier run/node<id>). Il
retrouve donc le meme ML-EID, l'adresse stable utilisee par l'interrogation.

Le routeur de bordure (noeud 5) est supervise de la meme facon : pendant son
absence, wpan0 disparait et plus aucune mesure n'arrive a l'hote (les capteurs
passent en retard puis perdus sur le dashboard, comme avec un vrai routeur de
bordure en panne) ; relance, il annonce de nouveau le prefixe OMR et les
capteurs reprennent leurs envois.

La supervision ne demarre qu'apres les demos : la demo 2/2 arrete elle-meme
le noeud 4 et ne doit pas etre concurrencee.
"""

import threading
import time

from .coap import coap_setup_node
from .config import BR_ID, NODE_DEFS, SED_NODE_ID, SUPERVISION_PERIOD_S, log
from .network import boot_node, ml_eid_of, setup_border_router, wait_omr
from .scenarios import configure_sed

ETATS_RATTACHES = ("leader", "router", "child")
DELAI_RATTACHEMENT_S = 90


def relancer_noeud(nodes, defn, dataset_hex, models):
    """Recree le noeud, attend son rattachement et remet son serveur CoAP."""
    nid = defn["id"]
    nodes[nid].stop()  # libere le journal et le processus de l'ancien noeud
    n = boot_node(defn, dataset_hex)
    try:
        fin = time.monotonic() + DELAI_RATTACHEMENT_S
        etat = ""
        while time.monotonic() < fin:
            etat = n.query("state")
            if etat in ETATS_RATTACHES:
                break
            time.sleep(2)
        else:
            raise RuntimeError(f"pas rattache au reseau ({etat})")
        if nid == BR_ID:
            setup_border_router(n)
        else:
            coap_setup_node(n)
            _, st = n.cmd(f"coap set {models[nid].next_json()}")
            if st != "Done":
                raise RuntimeError(f"coap set -> {st}")
    except Exception:
        n.stop()  # pas de processus orphelin si la relance echoue
        raise
    nodes[nid] = n
    if nid == SED_NODE_ID:
        # le pollperiod n'est pas persiste : sans lui le SED serait injoignable
        configure_sed(nodes)
    try:
        omr = wait_omr(nodes, [nid], timeout_s=30)[nid]
    except RuntimeError:
        omr = None  # pas de prefixe OMR pour l'instant (routeur de bordure absent)
    return etat, ml_eid_of(n), omr


def start_supervision(nodes, dataset_hex, models, ml_eids, omrs,
                      publisher) -> threading.Event:
    stopper = threading.Event()

    def run():
        while not stopper.wait(SUPERVISION_PERIOD_S):
            for d in NODE_DEFS:
                if stopper.is_set():
                    return
                if nodes[d["id"]].is_alive():
                    continue
                capteur = d["id"] != BR_ID
                eid = ml_eids.get(d["id"])
                log(f"SUPERVISION: noeud {d['id']} arrete, statut offline puis relance")
                if capteur:
                    publisher.publish_status(eid, False)
                try:
                    etat, nouvel_eid, omr = relancer_noeud(nodes, d, dataset_hex, models)
                    if omr:
                        omrs[d["id"]] = omr
                except Exception as exc:
                    # nouvel essai a la prochaine ronde
                    log(f"SUPERVISION: relance du noeud {d['id']} echouee: {exc}")
                    continue
                if not capteur:
                    # flash conserve : meme ML-EID, les capteurs le joignent a nouveau
                    log(f"SUPERVISION: routeur de bordure relance ({etat}), "
                        f"adresse OMR {omr}")
                    continue
                if nouvel_eid and nouvel_eid != eid:
                    log(f"SUPERVISION: ML-EID du noeud {d['id']} change: {eid} -> {nouvel_eid}")
                    ml_eids[d["id"]] = nouvel_eid
                    eid = nouvel_eid
                log(f"SUPERVISION: noeud {d['id']} relance ({etat}), ML-EID {eid}")
                publisher.publish_status(eid, True)

    threading.Thread(target=run, daemon=True, name="supervision").start()
    return stopper
