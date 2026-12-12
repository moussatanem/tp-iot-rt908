"""Phase CoAP : serveur /sensor par capteur, envoi des mesures, GET client.

Chaque capteur (noeuds 1 a 4), avec le CoAP de sa CLI OpenThread :
* sert sa derniere mesure sur la ressource /sensor (lue a la demande par GET) ;
* toutes les SENSOR_PERIOD_S, envoie sa mesure par un POST CoAP confirmable
  vers /measure, a l'adresse OMR du routeur de bordure (noeud 5). Le paquet
  traverse le maillage, puis le routeur de bordure le passe a Linux par wpan0,
  ou le serveur aiocoap le recoit (hote.py, collecte.py). Le pilote ne
  court-circuite jamais le reseau : une mesure qui n'arrive pas a l'hote du
  routeur de bordure n'est pas publiee.

Le client CoAP des interrogations est lui aussi sur l'hote Linux (aiocoap) :
le GET sort par wpan0, le routeur de bordure le route dans le maillage jusqu'a
l'adresse OMR du capteur.

Note CLI (verifiee sur cette version d'OpenThread) : pas de commande
"coap response" ; la reponse a un GET sur la ressource declaree par
"coap resource" est AUTOMATIQUE, avec le contenu "coap set".
"""

import json
import random
import threading
import time

from .config import (
    BR_ID,
    GET_RESPONSE_TIMEOUT_S,
    INJECT_INVALID_RATE,
    MEASURE_RESOURCE,
    SENSOR_DEFS,
    SENSOR_PERIOD_S,
    SENSOR_RESOURCE,
    log,
)
from . import hote
from .node import Node
from .sensor import SensorModel, make_invalid, validate_measure

# capteurs dont l'envoi periodique est suspendu (objet endormi en sommeil profond :
# un capteur qui dort ne mesure ni n'emet)
EN_PAUSE: set[int] = set()


def coap_setup_node(n: Node) -> None:
    """Serveur CoAP de la CLI d'un capteur : ressource /sensor."""
    for commande in ("coap start", f"coap resource {SENSOR_RESOURCE}"):
        _, st = n.cmd(commande)
        if st != "Done":
            raise RuntimeError(f"noeud {n.id}: {commande} -> {st}")


def coap_setup(nodes: dict[int, Node]) -> None:
    for d in SENSOR_DEFS:
        coap_setup_node(nodes[d["id"]])
        log(f"noeud {d['id']}: serveur CoAP demarre, ressource /{SENSOR_RESOURCE} declaree")


def post_measure(n: Node, br_addr: str, payload: dict) -> None:
    """Le capteur envoie sa mesure au routeur de bordure (POST CoAP confirmable)."""
    texte = json.dumps(payload, separators=(",", ":"))
    _, st = n.cmd(f"coap post {br_addr} {MEASURE_RESOURCE} con {texte}", timeout_s=3)
    if st != "Done":
        raise RuntimeError(f"coap post -> {st}")


def start_sensor_updater(nodes: dict[int, Node],
                         models: dict[int, SensorModel],
                         omrs: dict[int, str]) -> threading.Event:
    """Boucle des capteurs : mesure, mise a jour de /sensor, POST vers le BR.

    L'adresse du routeur de bordure est relue a chaque envoi dans `omrs` : la
    supervision la met a jour si le routeur de bordure est relance.
    """
    stopper = threading.Event()
    sequences = {d["id"]: 0 for d in SENSOR_DEFS}

    def run():
        while not stopper.is_set():
            for d in SENSOR_DEFS:
                n = nodes.get(d["id"])
                if n is None or not n.is_alive() or d["id"] in EN_PAUSE:
                    continue
                try:
                    measure = models[d["id"]].next_measure()
                    if INJECT_INVALID_RATE > 0 and random.random() < INJECT_INVALID_RATE:
                        measure = make_invalid(measure)
                    # derniere mesure servie sur /sensor (interrogation a la demande)
                    n.cmd("coap set "
                          + json.dumps(measure, separators=(",", ":")),
                          timeout_s=3)
                    sequences[d["id"]] += 1
                    post_measure(n, omrs[BR_ID], {**measure, "seq": sequences[d["id"]]})
                except Exception as exc:
                    log(f"envoi de la mesure du noeud {d['id']}: {exc}")
            stopper.wait(SENSOR_PERIOD_S)

    threading.Thread(target=run, daemon=True, name="sensor-updater").start()
    return stopper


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


def coap_get(adresse: str, timeout_s: float = GET_RESPONSE_TIMEOUT_S) -> tuple[bool, str]:
    """GET confirmable de l'hote du routeur de bordure vers /sensor d'un capteur.

    Un seul echange : si la requete se perd (enfant qui vient de se rattacher et
    n'a pas encore enregistre ses adresses aupres de son parent, radio simulee
    chargee), c'est aiocoap qui la retransmet, avec le meme Message ID.
    """
    return lire_reponse(*hote.HOTE.get(adresse, timeout_s))
