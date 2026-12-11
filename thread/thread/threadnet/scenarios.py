"""Scenarios de demonstration executes une fois le maillage forme.

Le client CoAP est toujours le routeur de bordure (noeud 5), la passerelle :
ses requetes traversent le maillage jusqu'aux capteurs.

* `demo_reject` : le noeud 3 envoie une mesure hors plage par le maillage ; le
  routeur de bordure la recoit, la rejette, la journalise et la compte.
* `demo_coap` : GET vers les 4 capteurs, puis arret du noeud 4 -> GET ->
  expiration documentee -> reveil -> GET de nouveau OK.
* `demo_sed`  : noeud 4 en objet terminal endormi, GET, mesure de l'expiration,
  reveil, reinterrogation.
"""

import json
import time

from .coap import EN_PAUSE, coap_get, coap_setup_node, post_measure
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
from .network import boot_node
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
    post_measure(nodes[3], result_nodes[BR_ID]["ml_eid"], {**bad, "seq": 0})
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

    log("DEMO 1/2 : GET vers chaque capteur (1, 2, 3, 4) depuis le routeur de bordure")
    for nid in (1, 2, 3, 4):
        ok, info = coap_get(nodes, BR_ID, result_nodes[nid])
        log(f"  routeur de bordure -> noeud {nid}: {'PASS' if ok else 'FAIL'} - {info}")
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
    out, st = nodes[BR_ID].cmd(f"coap get {result_nodes[4]['ml_eid']} sensor con",
                               timeout_s=6)
    if st != "Done":
        raise RuntimeError(f"envoi GET vers noeud mort: {st}")
    log("  GET emis vers le noeud 4 arrete, attente de l'expiration CoAP...")
    kind, line = nodes[BR_ID].wait_coap_event(("rerror",), t0, DEAD_GET_TIMEOUT_S)
    elapsed = time.time() - t0
    if kind == "timeout":
        # pas de ligne d'erreur CoAP de la CLI dans le delai du service :
        # l'expiration est declaree par le SERVICE (30 s dans l'architecture,
        # DEAD_GET_TIMEOUT_S ici en demo), pas par la pile. Observation
        # prolongee du log en parallele pour determiner si la CLI finit par
        # imprimer l'erreur (comportement documente dans thread-coap.md).
        log(f"  expiration au niveau service: {elapsed:.1f}s sans reponse "
            f"ni ligne d'erreur CLI (silence observé)")
    else:
        log(f"  expiration confirmee a {elapsed:.1f}s : {line.strip()}")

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
    if publisher is not None:
        publisher.publish_status(result_nodes[4]["ml_eid"], True)
    ok, info = coap_get(nodes, BR_ID, result_nodes[4])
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
    eid4 = result_nodes[SED_NODE_ID]["ml_eid"]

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

        log(f"  GET vers le noeud 4 endormi")
        t0 = time.time()
        out, st = nodes[BR_ID].cmd(f"coap get {eid4} sensor con", timeout_s=6)
        if st != "Done":
            raise RuntimeError(f"envoi GET vers noeud endormi: {st}")
        log(f"  requete emise, en attente de la reponse "
            f"(delai de garde {SED_GET_TIMEOUT_S:.0f}s)...")
        kind, line = nodes[BR_ID].wait_coap_event(("response", "rerror"), t0,
                                                  SED_GET_TIMEOUT_S)
        elapsed = time.time() - t0
        if kind == "timeout":
            log(f"  expiration declaree par le service a {elapsed:.1f}s : aucune "
                f"reponse, aucune erreur CLI (le parent garde la trame en "
                f"attente du poll)")
        elif kind == "rerror":
            log(f"  expiration CoAP du client a {elapsed:.1f}s, avant le delai de "
                f"garde : aucun ACK, la requete attend chez le parent du noeud "
                f"endormi ({line.strip()})")
        else:
            log(f"  reponse recue a {elapsed:.1f}s (le noeud a pole plus tot que "
                f"prevu) : {line.strip()}")

        # reveil : le noeud releve son parent a sa cadence normale
        log(f"  reveil: pollperiod {SED_POLLPERIOD_MS}ms "
            f"(le noeud releve son parent toutes les "
            f"{SED_POLLPERIOD_MS // 1000}s)")
        _, st = n4.cmd(f"pollperiod {SED_POLLPERIOD_MS}")
        if st != "Done":
            raise RuntimeError(f"noeud 4: reveil pollperiod -> {st}")
        EN_PAUSE.discard(SED_NODE_ID)
        kind, line = nodes[BR_ID].wait_coap_event(("response", "rerror"), t0, 15)
        if kind == "response":
            log(f"  trame bufferisee delivree au poll suivant : {line.strip()}")
        elif kind == "rerror":
            log(f"  la transaction CoAP du client avait expire : {line.strip()}")
        else:
            log("  aucune reponse tardive (transaction client deja close)")

        ok, info = coap_get(nodes, BR_ID, result_nodes[SED_NODE_ID])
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
