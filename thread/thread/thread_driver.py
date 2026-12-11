#!/usr/bin/env python3
"""Pilote du reseau Thread simule (4 noeuds) pour le TP IoT RT908 — v2 CoAP.

Monte 4 capteurs (1 Leader + 1 routeur + 2 enfants) et 1 routeur de bordure
(plateforme "simulation" d'OpenThread, radio virtuelle UDP), puis:

* active le serveur CoAP de chaque noeud : ressource "sensor" sur les capteurs,
  ressource "measure" sur le routeur de bordure ;
* chaque capteur mesure periodiquement (valeurs simulees, plages du sujet), sert
  sa derniere mesure sur /sensor et l'envoie par un POST CoAP confirmable au
  routeur de bordure, a travers le maillage ;
* le pilote, hote du routeur de bordure, publie sur MQTT ce que celui-ci a recu
  (validation, dedoublonnage, qualite de liaison) ;
* sequence de demo/test : GET CoAP vers les 4 capteurs depuis le routeur de
  bordure, puis arret du noeud 4 -> GET -> expiration documentee -> reveil du
  noeud 4 -> GET de nouveau OK ;
* scenario SED : noeud 4 en objet terminal endormi, GET, expiration, reveil.

Ce fichier n'est que le point d'entree : le code est dans le paquet threadnet/
(config, sensor, mqtt_publisher, node, coap, network, scenarios).

Lecture de stdout par blocs (thread lecteur par noeud) : l'invite ">" n'a pas
de fin de ligne, aucun readline() bloquant.

Sorties : dataset.txt, nodes.json, logs/*.log. Reste en avant-plan ; Ctrl-C
arrete proprement les noeuds.
"""

import json
import os
import random
import signal
import sys
import time
from datetime import datetime, timezone

from threadnet.coap import coap_setup, start_sensor_updater
from threadnet.collecte import Collecteur
from threadnet.config import (
    BIN_DIR,
    BR_ID,
    DATASET_FILE,
    LOG_DIR,
    MQTT_HOST,
    MQTT_PORT,
    MQTT_PREFIX,
    NODES_JSON,
    NODE_DEFS,
    RUN_DIR,
    SENSOR_DEFS,
    SENSOR_IDS,
    SENSOR_PERIOD_S,
    DEMOS,
    log,
)
from threadnet.interrogation import Interrogateur
from threadnet.mqtt_publisher import MqttPublisher
from threadnet.network import (
    boot_node,
    dataset_from_file,
    parse_ipaddr,
    wait_states,
)
from threadnet.node import Node
from threadnet.scenarios import configure_sed, demo_coap, demo_reject, demo_sed
from threadnet.sensor import SensorModel
from threadnet.supervision import start_supervision


def main() -> int:
    # "docker compose down" envoie SIGTERM : on le traite comme Ctrl-C pour
    # arreter proprement les 4 noeuds au lieu de les laisser orphelins.
    def _on_sigterm(signum, frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _on_sigterm)

    os.makedirs(LOG_DIR, exist_ok=True)
    os.makedirs(RUN_DIR, exist_ok=True)
    # nodes.json persiste dans le volume : sans ce nettoyage, le healthcheck du
    # conteneur ("test -s nodes.json") serait vert des le demarrage, avant meme
    # que le maillage soit forme, sur la foi du run precedent.
    if os.path.exists(NODES_JSON):
        os.remove(NODES_JSON)
    log("=" * 60)
    log("demarrage: reseau Thread + serveurs CoAP /sensor (TP RT908)")

    for d in NODE_DEFS:
        if not os.path.exists(os.path.join(BIN_DIR, d["bin"])):
            log(f"ERREUR: binaire manquant {BIN_DIR}/{d['bin']}")
            return 2

    nodes: dict[int, Node] = {}
    updater_stop = None
    supervision_stop = None
    ml_eids: dict[int, str] = {}
    # MQTT des le demarrage, comme l'hote d'un vrai routeur de bordure : une
    # demande d'interrogation recue pendant la formation du maillage est
    # enregistree et attend que le reseau soit pret (dans la limite de son
    # echeance) au lieu d'etre perdue ou refusee.
    publisher = MqttPublisher()
    interrogateur = Interrogateur(nodes, ml_eids, publisher)
    publisher.on_command = interrogateur.traiter
    publisher.start()
    interrogateur.reprendre()
    try:
        # 1) Leader + dataset
        hexval = dataset_from_file()
        premier_demarrage = hexval is None
        demos = (DEMOS == "toujours") or (DEMOS == "premier" and premier_demarrage)
        nodes[1] = Node(1, NODE_DEFS[0]["bin"])
        if hexval:
            log("dataset.txt recharge (relance a l'identique)")
        else:
            _, st = nodes[1].cmd("dataset init new")
            if st != "Done":
                raise RuntimeError(f"dataset init new -> {st}")
            _, st = nodes[1].cmd("dataset commit active")
            if st != "Done":
                raise RuntimeError(f"dataset commit active -> {st}")
            out, st = nodes[1].cmd("dataset active -x")
            if st != "Done" or not out:
                raise RuntimeError(f"dataset active -x -> {st}")
            hexval = out[0].strip()
            with open(DATASET_FILE, "w") as f:
                f.write(hexval + "\n")
            log(f"dataset genere et sauvegarde ({len(hexval)//2} octets)")
        out, st = nodes[1].cmd(f"dataset set active {hexval}")
        if st != "Done":
            raise RuntimeError(f"leader: dataset set active -> {st}")
        # demarrage du leader (ifconfig + pile Thread), comme les autres
        _, st = nodes[1].cmd("ifconfig up")
        if st != "Done":
            raise RuntimeError(f"leader: ifconfig up -> {st}")
        _, st = nodes[1].cmd("thread start")
        if st != "Done":
            raise RuntimeError(f"leader: thread start -> {st}")

        # 2) autres noeuds
        for d in NODE_DEFS[1:]:
            time.sleep(1.0)
            nodes[d["id"]] = boot_node(d, hexval)

        # 3) etats attendus
        states = wait_states(nodes)

        # 4) inventaire addresses
        result = {"nodes": []}
        for d in NODE_DEFS:
            n = nodes[d["id"]]
            rloc16 = n.query("rloc16")
            out, _ = n.cmd("ipaddr")
            addr = parse_ipaddr(out)
            if not addr["ml_eid"]:
                raise RuntimeError(f"noeud {d['id']}: ML-EID introuvable")
            result["nodes"].append({
                "node_id": d["id"],
                "binary": d["bin"],
                "border_router": bool(d.get("border_router")),
                "role": states[d["id"]],
                "rloc16": rloc16,
                "ml_eid": addr["ml_eid"][0],
            })
            log(f"noeud {d['id']} ({states[d['id']]}): "
                f"ML-EID={addr['ml_eid'][0]} RLOC16={rloc16}")

        # 5) publication MQTT + serveurs CoAP + modele capteur
        # ML-EID des capteurs seulement : le routeur de bordure n'est pas un capteur
        ml_eids.update({n["node_id"]: n["ml_eid"] for n in result["nodes"]
                        if n["node_id"] in SENSOR_IDS})
        br_eid = next(n["ml_eid"] for n in result["nodes"] if n["node_id"] == BR_ID)
        for eid in ml_eids.values():
            publisher.publish_status(eid, True)
        # reception des mesures au routeur de bordure (avant son serveur CoAP)
        Collecteur(nodes, ml_eids, publisher)
        coap_setup(nodes)
        out, _ = nodes[BR_ID].cmd("coap parameters request")
        log("parametres CoAP du routeur de bordure: " + " ".join(out))
        models = {d["id"]: SensorModel(d["id"], random.Random(1000 + d["id"]))
                  for d in SENSOR_DEFS}
        # premier contenu immediatement, avant tout GET
        for d in SENSOR_DEFS:
            nodes[d["id"]].cmd(f"coap set {models[d['id']].next_json()}")
        updater_stop = start_sensor_updater(nodes, models, br_eid)
        log(f"capteurs actifs: mesure toutes les {SENSOR_PERIOD_S:.0f}s, envoyee "
            f"par POST CoAP au routeur de bordure ({br_eid})")

        # 5bis) configuration SED du noeud 4 (objet terminal endormi)
        configure_sed(nodes)

        result_nodes = {n["node_id"]: n for n in result["nodes"]}
        if demos:
            # 5ter) demo de rejet : une mesure hors plage, garantie
            demo_reject(nodes, result_nodes, models, publisher)

            # 6) sequence de demo/test (chargee une fois, journalisee)
            result_nodes = demo_coap(nodes, {
                "nodes": result["nodes"],
                "dataset_hex": hexval,
            }, publisher)

            # 6bis) scenario "noeud endormi" (SED) — ajoute apres la demo CoAP
            demo_sed(nodes, result_nodes, publisher)
        else:
            log(f"demos sautees (THREAD_DEMOS={DEMOS}, reseau deja forme) : "
                f"service disponible des le rattachement")

        # 7) noeuds.json
        result["dataset_hex"] = hexval
        result["dataset_file"] = "dataset.txt"
        result["resource"] = "sensor"
        result["border_router"] = {"node_id": BR_ID, "ml_eid": br_eid,
                                   "resource": "measure"}
        result["coap_note"] = ("mesures: POST CoAP confirmable capteur -> routeur "
                               "de bordure /measure ; interrogation: GET /sensor "
                               "depuis le routeur de bordure, reponse automatique "
                               "de la CLI avec le contenu 'coap set'")
        result["mqtt"] = {
            "enabled": publisher.client is not None,
            "host": MQTT_HOST,
            "port": MQTT_PORT,
            "prefix": MQTT_PREFIX,
            "topic_up": f"{MQTT_PREFIX}/thread/up/<ml_eid>",
            "topic_status": f"{MQTT_PREFIX}/node/<ml_eid>/status",
            "topic_driver": f"{MQTT_PREFIX}/thread/driver/status",
            "topic_cmd": f"{MQTT_PREFIX}/thread/cmd/<ml_eid>",
            "topic_query": f"{MQTT_PREFIX}/node/<ml_eid>/query",
        }
        result["generated_at"] = datetime.now(timezone.utc).isoformat()
        with open(NODES_JSON, "w") as f:
            json.dump(result, f, indent=2)
        log(f"nodes.json ecrit: {NODES_JSON}")
        interrogateur.pret.set()
        log("interrogations a la demande acceptees sur thread/cmd/<ml_eid>")
        # apres les demos : un noeud qui s'arrete est declare perdu puis relance
        supervision_stop = start_supervision(nodes, hexval, models, ml_eids, publisher)
        log("supervision des noeuds active (relance automatique)")
        log("RESEAU EN FONCTION + CoAP /sensor actif "
            "(Ctrl-C pour arreter proprement)")

        signal.pause()
        return 0
    except KeyboardInterrupt:
        log("SIGINT recu")
        return 0
    except Exception as exc:
        log(f"ERREUR: {exc}")
        return 1
    finally:
        # avant l'arret des noeuds, sinon la supervision les relancerait
        if supervision_stop is not None:
            supervision_stop.set()
        if updater_stop is not None:
            updater_stop.set()
        for eid in ml_eids.values():
            publisher.publish_status(eid, False)
        publisher.close()
        for n in nodes.values():
            n.stop()


if __name__ == "__main__":
    sys.exit(main())
