"""Phase CoAP : serveur /sensor par capteur, envoi des mesures, GET client.

Chaque capteur (noeuds 1 a 4) :
* sert sa derniere mesure sur la ressource /sensor (lue a la demande par GET) ;
* toutes les SENSOR_PERIOD_S, envoie sa mesure par un POST CoAP confirmable
  vers /measure du routeur de bordure (noeud 5), a travers le maillage.
  La reception est traitee par collecte.py. Le pilote ne court-circuite
  jamais le reseau : une mesure qui n'arrive pas au routeur de bordure n'est
  pas publiee.

Notes CLI (verifiees sur cette version d'OpenThread) :
* pas de commande "coap response" : la reponse a un GET sur la ressource
  declaree par "coap resource" est AUTOMATIQUE, avec le contenu "coap set" ;
* la reponse s'affiche cote client en HEX (" with payload: 7b22..."), car
  OutputBytes imprime "%02x" par octet ;
* GET confirmable ("con") vers un noeud mort : apres retransmissions CoAP,
  la CLI imprime "coap receive response error <n>: <raison>".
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
    NODE_DEFS,
    SENSOR_DEFS,
    SENSOR_PERIOD_S,
    SENSOR_RESOURCE,
    log,
)
from .node import Node
from .sensor import SensorModel, make_invalid, validate_measure

# capteurs dont l'envoi periodique est suspendu (objet endormi en sommeil profond :
# un capteur qui dort ne mesure ni n'emet)
EN_PAUSE: set[int] = set()


def parse_coap_response(line: str) -> tuple[str, bytes]:
    # "coap response from fd..:..  with payload: 7b22..."
    m = line.split("with payload:")
    addr = m[0].replace("coap response from", "").strip()
    # l'adresse peut etre suivie d'options (ex. OBS=); on garde le 1er token
    addr = addr.split()[0]
    if len(m) < 2:
        return addr, b""
    hx = m[1].strip().split()[0]
    return addr, bytes.fromhex(hx)


def hex_payload_to_json(raw: bytes) -> dict:
    return json.loads(raw.decode("utf-8"))


def resource_of(node_id: int) -> str:
    return MEASURE_RESOURCE if node_id == BR_ID else SENSOR_RESOURCE


def coap_setup_node(n: Node) -> None:
    """Serveur CoAP du noeud : /measure (routeur de bordure) ou /sensor (capteur)."""
    for commande in ("coap start", f"coap resource {resource_of(n.id)}"):
        _, st = n.cmd(commande)
        if st != "Done":
            raise RuntimeError(f"noeud {n.id}: {commande} -> {st}")


def coap_setup(nodes: dict[int, Node]) -> None:
    for d in NODE_DEFS:
        coap_setup_node(nodes[d["id"]])
        log(f"noeud {d['id']}: serveur CoAP demarre, ressource "
            f"/{resource_of(d['id'])} declaree")


def post_measure(n: Node, br_eid: str, payload: dict) -> None:
    """Le capteur envoie sa mesure au routeur de bordure (POST CoAP confirmable)."""
    texte = json.dumps(payload, separators=(",", ":"))
    _, st = n.cmd(f"coap post {br_eid} {MEASURE_RESOURCE} con {texte}", timeout_s=3)
    if st != "Done":
        raise RuntimeError(f"coap post -> {st}")


def start_sensor_updater(nodes: dict[int, Node],
                         models: dict[int, SensorModel],
                         br_eid: str) -> threading.Event:
    """Boucle des capteurs : mesure, mise a jour de /sensor, POST vers le BR."""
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
                    post_measure(n, br_eid, {**measure, "seq": sequences[d["id"]]})
                except Exception as exc:
                    log(f"envoi de la mesure du noeud {d['id']}: {exc}")
            stopper.wait(SENSOR_PERIOD_S)

    threading.Thread(target=run, daemon=True, name="sensor-updater").start()
    return stopper


def coap_get(nodes: dict[int, Node], src: int, target: dict,
             timeout_s: float = GET_RESPONSE_TIMEOUT_S,
             attempts: int = 3) -> tuple[bool, str]:
    """GET depuis le noeud src vers target['ml_eid']; valide le JSON.

    Plusieurs tentatives : juste apres son rattachement, un enfant n'a pas
    encore enregistre ses adresses aupres de son parent, et la premiere
    requete est perdue sans aucune erreur. Une radio simulee perd aussi des
    trames quand la machine est chargee. Un GET est idempotent : le reemettre
    ne coute rien et evite un echec de demo sans cause reelle.
    """
    node = nodes[src]
    last = "pas de reponse ni erreur dans le delai"
    for attempt in range(attempts):
        t0 = time.time()
        out, st = node.cmd(f"coap get {target['ml_eid']} sensor con",
                           timeout_s=6)
        if st != "Done":
            return False, f"envoi GET echoue: {st}"
        # Ne retenir que la reponse venant du noeud interroge. Les
        # retransmissions d'une transaction precedente peuvent arriver apres
        # t0 : sans ce filtre, un GET vers le noeud 3 peut rendre le payload
        # du noeud 2.
        deadline = time.monotonic() + timeout_s
        line = None
        rerror = None
        while time.monotonic() < deadline:
            for kind, ev_line, epoch in node.events_since(t0):
                if kind == "rerror":
                    rerror = ev_line
                elif kind == "response":
                    addr, _ = parse_coap_response(ev_line)
                    if addr == target["ml_eid"]:
                        line = ev_line
                        break
            if line is not None:
                break
            time.sleep(0.2)
        if line is None:
            last = (rerror.strip() if rerror
                    else "pas de reponse ni erreur dans le delai")
            if attempt + 1 < attempts:
                time.sleep(1.0)
            continue
        addr, raw = parse_coap_response(line)
        try:
            measure = hex_payload_to_json(raw)
        except Exception as exc:
            return False, f"payload non decodable: {exc} (ligne: {line.strip()})"
        rej = validate_measure(measure)
        if rej:
            log(f"WARNING: reponse GET rejetee noeud={target['ml_eid']} ({rej}) "
                f"mesure={measure}")
            return False, f"JSON invalide ({rej}): {measure}"
        return True, json.dumps(measure)
    return False, last
