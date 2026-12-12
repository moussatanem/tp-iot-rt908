"""Scenarios de demonstration executes une fois le maillage forme.

Le client CoAP est l'hote Linux du routeur de bordure (noeud 5) : ses requetes
sortent par wpan0 et le routeur de bordure les route dans le maillage jusqu'a
l'adresse OMR des capteurs.

* `demo_reject` : le noeud 3 envoie une mesure hors plage par le maillage ; le
  routeur de bordure la recoit, la rejette, la journalise et la compte.
* `demo_coap` : GET vers les 4 capteurs, puis arret du noeud 4 -> GET ->
  expiration documentee -> reveil -> GET de nouveau OK.
* `demo_sed`  : noeud 4 en objet terminal endormi, GET, mesure de l'expiration,
  reveil, reinterrogation.
"""

import json
import time

from . import hote
from .coap import EN_PAUSE, coap_get, coap_setup_node, lire_reponse, post_measure
from .config import (
    BR_ID,
    DEAD_GET_TIMEOUT_S,
    NODE_DEFS,
    SED_GET_TIMEOUT_S,
    SED_NODE_ID,
    SED_POLLPERIOD_MS,
    SED_SLEEP_POLLPERIOD_MS,
    log,
)
from .mqtt_publisher import MqttPublisher
from .network import boot_node, wait_omr
from .node import Node
from .sensor import STATS, make_invalid


def demo_reject(nodes: dict[int, Node], result_nodes: dict[int, dict],
                models: dict, publisher: "MqttPublisher | None" = None) -> None:
    """Une mesure hors plage, garantie et reproductible (demo video).

    Elle suit le meme chemin qu'une mesure normale : POST du capteur, maillage,
    routeur de bordure, validation. Numero de sequence 0, hors de la suite
    normale du capteur, pour ne pas etre pris pour un doublon.
    """
    log("DEMO rejet : le noeud 3 envoie une mesure hors plage au routeur de bordure")
    bad = make_invalid(models[3].next_measure())
    avant = STATS["rejected"]
    post_measure(nodes[3], result_nodes[BR_ID]["omr"], {**bad, "seq": 0})
    fin = time.monotonic() + 15
    while STATS["rejected"] == avant and time.monotonic() < fin:
        time.sleep(0.2)
    if STATS["rejected"] == avant:
        raise RuntimeError("mesure hors plage non rejetee par le routeur de bordure")
    log(f"  rejet confirme a la reception, compteurs: received={STATS['received']} "
        f"rejected={STATS['rejected']}")


def demo_coap(nodes: dict[int, Node], state: dict,
              publisher: "MqttPublisher | None" = None) -> dict[int, dict]:
    result_nodes = {n["node_id"]: n for n in state["nodes"]}

    log("DEMO 1/2 : GET vers chaque capteur (1, 2, 3, 4) depuis l'hote du routeur de bordure")
    for nid in (1, 2, 3, 4):
        ok, info = coap_get(result_nodes[nid]["omr"])
        log(f"  hote -> noeud {nid} ({result_nodes[nid]['omr']}): "
            f"{'PASS' if ok else 'FAIL'} - {info}")
        if not ok:
            raise RuntimeError(f"GET BR->n{nid}: {info}")
    log("  les 4 capteurs repondent a travers le maillage")

    # robustesse : noeud 4 arrete, GET -> expiration, reveil, GET ok
    log("DEMO 2/2 : arret du noeud 4, puis GET -> expiration documentee")
    nodes[4].stop()
    if publisher is not None:
        publisher.publish_status(result_nodes[4]["ml_eid"], False)
    time.sleep(3)
    t0 = time.time()
    log("  GET emis vers le noeud 4 arrete, attente de l'expiration CoAP...")
    kind, info = hote.HOTE.get(result_nodes[4]["omr"], DEAD_GET_TIMEOUT_S)
    elapsed = time.time() - t0
    if kind == "timeout":
        # aucune reponse : l'expiration est declaree par le SERVICE
        log(f"  expiration au niveau service: {elapsed:.1f}s sans reponse")
    elif kind == "error":
        # fin des retransmissions CoAP, ou ICMPv6 du maillage (adresse injoignable)
        log(f"  echec confirme a {elapsed:.1f}s : {info}")
    else:
        raise RuntimeError("le noeud 4 arrete a repondu")

    log("  reprise: recreation du noeud 4 (meme dataset, meme flash)")
    nodes[4] = boot_node(NODE_DEFS[3], state["dataset_hex"])
    t_wait = time.monotonic() + 90
    state4 = ""
    while time.monotonic() < t_wait:
        state4 = nodes[4].query("state")
        if state4 == "child":
            break
        time.sleep(2)
    else:
        raise RuntimeError(f"noeud 4 non rattache: {state4}")
    coap_setup_node(nodes[4])
    # Le noeud recree repart au pollperiod par defaut (236 s) : sans cette
    # ligne il serait injoignable et le GET ci-dessous echouerait.
    configure_sed(nodes)
    # adresse OMR relue : SLAAC la redonne a partir des donnees reseau
    result_nodes[4]["omr"] = wait_omr(nodes, [4])[4]
    if publisher is not None:
        publisher.publish_status(result_nodes[4]["ml_eid"], True)
    ok, info = coap_get(result_nodes[4]["omr"])
    log(f"  noeud 4 rattache (state={state4}), GET: "
        f"{'PASS' if ok else 'FAIL'} - {info}")
    if not ok:
        raise RuntimeError(f"apres reprise, GET vers n4: {info}")
    return result_nodes


def configure_sed(nodes: dict[int, Node]) -> None:
    """Applique la configuration SED au noeud 4. Idempotent.

    Deux pieges que cette fonction neutralise :

    * le `mode` est persiste dans le flash du noeud, donc un arret brutal
      pendant une demo precedente peut laisser un sommeil profond qui rendrait
      le noeud injoignable des le demarrage suivant ;
    * le `pollperiod`, lui, n'est PAS persiste : un noeud recree repart au
      defaut (236 s), donc injoignable lui aussi.

    On repose donc toujours les deux, et on ne change le mode que s'il n'est
    pas deja bon (le changer detache le noeud et coute un rattachement).
    """
    n4 = nodes[SED_NODE_ID]
    if n4.query("mode") != "-":
        _, st = n4.cmd("mode -")
        if st != "Done":
            raise RuntimeError(f"noeud {SED_NODE_ID}: mode - -> {st}")
        # Changer le mode detache le noeud : il se rattache ensuite tout seul.
        t_wait = time.monotonic() + 90
        state = ""
        while time.monotonic() < t_wait:
            state = n4.query("state")
            if state == "child":
                break
            time.sleep(2)
        if state != "child":
            raise RuntimeError(f"noeud {SED_NODE_ID}: pas revenu a child apres "
                               f"mode - ({state})")
    _, st = n4.cmd(f"pollperiod {SED_POLLPERIOD_MS}")
    if st != "Done":
        raise RuntimeError(f"noeud {SED_NODE_ID}: pollperiod -> {st}")
    log(f"noeud {SED_NODE_ID}: SED configure (mode={n4.query('mode')} "
        f"pollperiod={n4.query('pollperiod')}ms state={n4.query('state')})")


def demo_sed(nodes: dict[int, Node], result_nodes: dict[int, dict],
             publisher: "MqttPublisher | None" = None) -> None:
    """Interroge le noeud 4 endormi, mesure l'expiration, reveille, reinterroge.

    Le noeud n'est jamais arrete : son processus tourne, il reste `child` du
    leader. Seule sa radio est coupee entre deux polls. Le parent (le leader)
    garde donc la trame en attente au lieu de la jeter — c'est ce qui distingue
    ce scenario de celui du noeud arrete (DEMO 2/2), ou le silence est total.

    La configuration SED elle-meme est posee par `configure_sed` au demarrage ;
    ici on ne fait que la creuser (sommeil profond) puis la retablir.
    """
    n4 = nodes[SED_NODE_ID]
    omr4 = result_nodes[SED_NODE_ID]["omr"]

    # etat de reference : les autres noeuds ne doivent pas bouger
    autres = [d["id"] for d in NODE_DEFS if d["id"] != SED_NODE_ID]
    before = {nid: nodes[nid].query("state") for nid in autres}

    log("DEMO 3/3 : interrogation du noeud 4 endormi (SED)")
    try:
        mode_now = n4.query("mode")
        poll_now = n4.query("pollperiod")
        state4 = n4.query("state")
        log(f"  noeud 4: mode={mode_now} pollperiod={poll_now}ms state={state4}")
        if mode_now != "-":
            raise RuntimeError(f"noeud 4: rx-on-when-idle non desactive "
                               f"(mode={mode_now})")
        if state4 != "child":
            raise RuntimeError(f"noeud 4: n'est pas child ({state4})")

        # sommeil profond : le noeud ne releve plus son parent avant 120 s,
        # donc aucun poll pendant le delai de garde du service.
        log(f"  sommeil profond: pollperiod {SED_SLEEP_POLLPERIOD_MS}ms "
            f"(aucun poll avant {SED_SLEEP_POLLPERIOD_MS // 1000}s)")
        # un capteur en sommeil profond ne mesure ni n'emet
        EN_PAUSE.add(SED_NODE_ID)
        _, st = n4.cmd(f"pollperiod {SED_SLEEP_POLLPERIOD_MS}")
        if st != "Done":
            raise RuntimeError(f"noeud 4: sommeil profond -> {st}")
        # Juste apres son dernier POST, le SED interroge encore vite son parent
        # pour recevoir l'ACK CoAP : on laisse passer ces polls rapides, sinon
        # le GET serait delivre tout de suite et le sommeil ne se verrait pas.
        time.sleep(SED_POLLPERIOD_MS / 1000 + 2)

        log(f"  GET vers le noeud 4 endormi")
        t0 = time.time()
        # GET lance sans l'attendre : aiocoap continue de retransmettre, une
        # reponse tardive (au reveil) arrive donc encore sur la meme transaction
        futur = hote.HOTE.get_futur(omr4)
        log(f"  requete emise, en attente de la reponse "
            f"(delai de garde {SED_GET_TIMEOUT_S:.0f}s)...")
        fin = time.monotonic() + SED_GET_TIMEOUT_S
        while not futur.done() and time.monotonic() < fin:
            time.sleep(0.2)
        elapsed = time.time() - t0
        if not futur.done():
            log(f"  expiration declaree par le service a {elapsed:.1f}s : aucune "
                f"reponse (le parent garde la trame en attente du poll)")
        else:
            kind, info = futur.result()
            log(f"  resultat a {elapsed:.1f}s, avant le delai de garde : {kind} "
                f"{lire_reponse(kind, info)[1]}")

        # reveil : le noeud releve son parent a sa cadence normale
        log(f"  reveil: pollperiod {SED_POLLPERIOD_MS}ms "
            f"(le noeud releve son parent toutes les "
            f"{SED_POLLPERIOD_MS // 1000}s)")
        _, st = n4.cmd(f"pollperiod {SED_POLLPERIOD_MS}")
        if st != "Done":
            raise RuntimeError(f"noeud 4: reveil pollperiod -> {st}")
        EN_PAUSE.discard(SED_NODE_ID)
        if not futur.done():
            fin = time.monotonic() + 15
            while not futur.done() and time.monotonic() < fin:
                time.sleep(0.2)
            if futur.done():
                ok, info = lire_reponse(*futur.result())
                log(f"  trame bufferisee delivree au poll suivant, reponse a "
                    f"{time.time() - t0:.1f}s : {'PASS' if ok else 'FAIL'} - {info}")
            else:
                futur.cancel()
                log("  aucune reponse tardive (transaction CoAP abandonnee)")

        ok, info = coap_get(omr4)
        log(f"  GET apres reveil: {'PASS' if ok else 'FAIL'} - {info}")
        if not ok:
            raise RuntimeError(f"GET apres reveil vers n4: {info}")
    finally:
        # Le pollperiod est persiste dans le flash du noeud : si on laisse le
        # sommeil profond en place, le noeud redemarre muet et toutes les
        # requetes suivantes expirent. D'ou le finally — il couvre aussi
        # Ctrl-C et SIGTERM (docker compose down).
        EN_PAUSE.discard(SED_NODE_ID)
        try:
            n4.cmd(f"pollperiod {SED_POLLPERIOD_MS}")
        except Exception as exc:
            log(f"  restauration du noeud 4 impossible: {exc}")

    after = {nid: nodes[nid].query("state") for nid in autres}
    # le sommeil du noeud 4 ne doit detacher personne ; une promotion enfant ->
    # routeur d'un FTD pendant la demo est normale et n'est pas une erreur
    rattaches = ("leader", "router", "child")
    detaches = {nid: e for nid, e in after.items() if e not in rattaches}
    if detaches:
        raise RuntimeError(f"noeuds detaches pendant la demo SED: {before} -> {after}")
    log(f"  noeud 4 laisse en SED: mode={n4.query('mode')} "
        f"pollperiod={n4.query('pollperiod')}ms state={n4.query('state')}")
    log(f"  les autres noeuds restent rattaches: {before} -> {after}")
