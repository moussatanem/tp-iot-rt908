"""Configuration du pilote : chemins, topologie, delais, publication MQTT.

Tout est surchargeable par l'environnement, pour que le meme code tourne sur
l'hote (binaires OpenThread dans ~/src/ot-ns) et dans le conteneur du TP
(OT_BIN_DIR=/opt/ot/bin, THREAD_STATE_DIR=/app/state).
"""

import os
from datetime import datetime, timezone

# Racine du projet = dossier parent du paquet. C'est la que vont dataset.txt,
# nodes.json, run/ et logs/ quand rien n'est surcharge.
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

BIN_DIR = os.environ.get(
    "OT_BIN_DIR",
    os.path.expanduser(
        "~/src/ot-ns/openthread/build/simulation/examples/apps/cli"
    ),
)
STATE_DIR = os.environ.get("THREAD_STATE_DIR", HERE)
RUN_DIR = os.path.join(STATE_DIR, "run")
LOG_DIR = os.path.join(STATE_DIR, "logs")
DATASET_FILE = os.path.join(STATE_DIR, "dataset.txt")
NODES_JSON = os.path.join(STATE_DIR, "nodes.json")
# interrogations acceptees et pas encore terminees (reprises au redemarrage)
QUERIES_JSON = os.path.join(STATE_DIR, "interrogations.json")

# Noeuds 1 a 4 : les capteurs (2 FTD routeurs, dont le Leader en general, et
# 2 objets terminaux). expected_state "leader"/"router" = FTD routeur : le
# Leader est elu par Thread, network.topology_ok accepte n'importe quel FTD.
# Noeud 5 : le routeur de bordure (Border Router). C'est ot-cli en version POSIX,
# comme sur un OTBR : il pilote un RCP (ot-rcp, radio simulee) et cree l'interface
# wpan0 dans le Linux du conteneur. Il annonce un prefixe OMR et route les paquets
# IPv6 entre le maillage et Linux, ou tourne le CoAP de la plateforme (hote.py).
NODE_DEFS = [
    {"id": 1, "bin": "ot-cli-ftd", "expected_state": "leader"},
    {"id": 2, "bin": "ot-cli-ftd", "expected_state": "router"},
    {"id": 3, "bin": "ot-cli-mtd", "expected_state": "child"},
    {"id": 4, "bin": "ot-cli-mtd", "expected_state": "child"},
    {"id": 5, "bin": "ot-cli", "rcp": "ot-rcp", "expected_state": "router",
     "border_router": True},
]
BR_ID = 5
# interface Thread creee par le routeur de bordure dans le Linux du conteneur
BR_INTERFACE = os.environ.get("THREAD_BR_INTERFACE", "wpan0")
# Prefixe OMR (Off-Mesh Routable) annonce par le routeur de bordure dans les donnees
# reseau, drapeaux "paros" : preferred, SLAAC (chaque noeud s'y donne une adresse),
# route par defaut via le BR, on-mesh, stable (diffuse aussi aux objets endormis).
OMR_PREFIX = os.environ.get("THREAD_OMR_PREFIX", "fd11:22::/64")
COAP_PORT = 5683
SENSOR_DEFS = [d for d in NODE_DEFS if not d.get("border_router")]
SENSOR_IDS = [d["id"] for d in SENSOR_DEFS]
# ressource CoAP du routeur de bordure qui recoit les mesures (POST)
MEASURE_RESOURCE = "measure"
# ressource CoAP de chaque capteur, lue a la demande (GET)
SENSOR_RESOURCE = "sensor"

STATE_TIMEOUT_S = 240
POLL_INTERVAL_S = 3
SENSOR_PERIOD_S = 4.0      # periode de mesure et d'envoi de chaque capteur
# qualite de liaison d'un capteur (lue chez son parent ou son voisin) : relue au plus
# toutes les N secondes, pour ne pas saturer les CLI
LINK_QUALITY_REFRESH_S = 20.0
# Un GET CoAP confirmable est retransmis par aiocoap avec les parametres de la
# RFC 7252 (ACK_TIMEOUT 2 s, x1,5 au plus, doublement, MAX_RETRANSMIT 4) :
# l'echange expire entre 62 et 93 s (MAX_TRANSMIT_WAIT) sans ACK.
GET_RESPONSE_TIMEOUT_S = 95.0
DEAD_GET_TIMEOUT_S = 100.0  # GET vers un noeud arrete : expiration CoAP attendue

# Scenario "noeud endormi" (SED). Le noeud 4 coupe sa radio (rx-on-when-idle
# false) et ne releve son parent que toutes les SED_POLLPERIOD_MS. Le parent
# bufferise la trame : la requete n'est ni perdue ni delivree, elle attend le
# poll suivant. C'est toute la difference avec un noeud arrete, ou le parent
# n'a plus d'enfant et jette la trame immediatement.
SED_NODE_ID = 4
SED_POLLPERIOD_MS = 5000        # poll normal du SED : config durable du noeud 4
SED_SLEEP_POLLPERIOD_MS = 120000  # sommeil profond : aucun poll pendant le delai de garde
SED_GET_TIMEOUT_S = 30.0        # expiration declaree par le service
# Interrogation a la demande (thread/cmd/<ml_eid>) : meme delai que le SED,
# docs/architecture.md §6.
QUERY_TIMEOUT_S = float(os.environ.get("QUERY_TIMEOUT_S", "30"))
# Periode de verification des processus des noeuds (relance d'un noeud mort).
SUPERVISION_PERIOD_S = float(os.environ.get("SUPERVISION_PERIOD_S", "5"))

# Publication MQTT (modele de donnees commun, docs/architecture.md §4).
# Tout est surchargeable par l'environnement : le conteneur du TP passera
# MQTT_HOST=mosquitto.
MQTT_HOST = os.environ.get("MQTT_HOST", "127.0.0.1")
# TLS : port 8883, certificat du broker verifie avec la CA du projet (volume
# mqtt-secrets). MQTT_CA_FILE vide = connexion en clair (broker de test local).
MQTT_PORT = int(os.environ.get("MQTT_PORT", "8883"))
MQTT_CA_FILE = os.environ.get("MQTT_CA_FILE", "")
# duree pendant laquelle le broker garde la session du pilote apres une deconnexion
MQTT_SESSION_EXPIRY = int(os.environ.get("MQTT_SESSION_EXPIRY", "3600"))
MQTT_USER = os.environ.get("MQTT_USER") or None
MQTT_PASS = os.environ.get("MQTT_PASS") or None
# Dans le conteneur, le mot de passe est lu dans le fichier genere par le
# broker au premier demarrage (volume mqtt-secrets), pas dans l'environnement.
MQTT_PASS_FILE = os.environ.get("MQTT_PASS_FILE")
if not MQTT_PASS and MQTT_PASS_FILE and os.path.exists(MQTT_PASS_FILE):
    with open(MQTT_PASS_FILE) as f:
        MQTT_PASS = f.read().strip() or None
MQTT_PREFIX = os.environ.get("MQTT_PREFIX", "tpiot/site").rstrip("/")

# Demos de demarrage (rejet, GET, noeud arrete, SED) : elles occupent le reseau
# ~80 s. "premier" (defaut) : seulement au premier demarrage (dataset neuf), un
# redemarrage remet le service en route des le rattachement, comme une vraie
# passerelle ; "toujours" ; "jamais".
DEMOS = os.environ.get("THREAD_DEMOS", "premier")

# Injection de mesures hors plage (demo de rejet, exigence sujet).
# 0.0 par defaut : aucun rejet en continu sauf la mesure garantie en debut de demo.
INJECT_INVALID_RATE = float(os.environ.get("INJECT_INVALID_RATE", "0"))


def log(msg: str) -> None:
    line = f"[{datetime.now().strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    with open(os.path.join(LOG_DIR, "driver.log"), "a") as f:
        f.write(line + "\n")


def iso_now() -> str:
    return (datetime.now(timezone.utc).isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"))
