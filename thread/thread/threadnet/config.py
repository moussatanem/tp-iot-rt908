"""Configuration commune au routeur de bordure et aux capteurs.

Un conteneur par noeud Thread : le meme code tourne en routeur de bordure
(routeur.py) ou en capteur (capteur.py), regle par l'environnement.

La radio simulee d'OpenThread passe en multicast UDP (224.0.0.116) sur
l'interface donnee par -L : ici l'interface du reseau Docker « radio Thread »,
partage par tous les noeuds. Chaque noeud y a un numero (1 a 4 : capteurs,
5 : routeur de bordure), qui fixe son port et son adresse MAC simulee.
"""

import ipaddress
import os
import subprocess
from datetime import datetime, timezone

BIN_DIR = os.environ.get("OT_BIN_DIR", "/opt/ot/bin")
# flash du noeud (ML-EID stable d'un demarrage a l'autre) et journaux de la CLI
STATE_DIR = os.environ.get("THREAD_STATE_DIR", "/app/state")
LOG_DIR = os.path.join(STATE_DIR, "logs")
# dossier partage : dataset du reseau et adresse du routeur de bordure, ecrits
# par le routeur de bordure, lus par les capteurs (en lecture seule)
RESEAU_DIR = os.environ.get("THREAD_RESEAU_DIR", "/reseau")
DATASET_FILE = os.path.join(RESEAU_DIR, "dataset.txt")
ROUTEUR_FILE = os.path.join(RESEAU_DIR, "routeur.txt")

# numero du noeud sur la radio simulee
NODE_ID = int(os.environ.get("NODE_ID", "5"))
# sous-reseau IPv4 du reseau Docker « radio Thread » : l'interface qui y est
# reliee porte la radio simulee
RADIO_SUBNET = os.environ.get("THREAD_RADIO_SUBNET", "10.208.90.0/24")

# --- routeur de bordure ------------------------------------------------------
# interface Thread creee par ot-cli POSIX dans le Linux du conteneur
BR_INTERFACE = os.environ.get("THREAD_BR_INTERFACE", "wpan0")
# Prefixe OMR (Off-Mesh Routable) annonce dans les donnees reseau, drapeaux
# "paros" : preferred, SLAAC (chaque noeud s'y donne une adresse), route par
# defaut via le BR, on-mesh, stable (diffuse aussi aux objets endormis).
OMR_PREFIX = os.environ.get("THREAD_OMR_PREFIX", "fd11:22::/64")
CAPTEURS_JSON = os.path.join(STATE_DIR, "capteurs.json")
# interrogations acceptees et pas encore terminees (reprises au redemarrage)
QUERIES_JSON = os.path.join(STATE_DIR, "interrogations.json")
# Un capteur envoie une mesure toutes les 4 s : sans nouvelle au bout de 20 s
# (5 envois manques), le routeur de bordure le declare offline.
DELAI_PERDU_S = float(os.environ.get("DELAI_PERDU", "20"))

# --- capteur -----------------------------------------------------------------
OT_BINARY = os.environ.get("OT_BINARY", "ot-cli-ftd")
# objet terminal endormi (SED) : radio coupee entre deux releves du parent
SED = os.environ.get("SED", "0") == "1"
SED_POLLPERIOD_MS = 5000
SENSOR_PERIOD_S = 4.0
# taux de mesures volontairement hors plage (demonstration du rejet)
INJECT_INVALID_RATE = float(os.environ.get("INJECT_INVALID_RATE", "0"))

# --- CoAP ----------------------------------------------------------------------
COAP_PORT = 5683
MEASURE_RESOURCE = "measure"   # ressource du routeur de bordure (POST des mesures)
SENSOR_RESOURCE = "sensor"     # ressource de chaque capteur (GET a la demande)
STATE_TIMEOUT_S = 240
# Interrogation a la demande (thread/cmd/<ml_eid>) : delai d'expiration.
QUERY_TIMEOUT_S = float(os.environ.get("QUERY_TIMEOUT_S", "30"))

# --- MQTT (routeur de bordure seulement) -----------------------------------------
MQTT_HOST = os.environ.get("MQTT_HOST", "127.0.0.1")
# TLS : port 8883, certificat du broker verifie avec la CA du projet.
# MQTT_CA_FILE vide = connexion en clair (broker de test local).
MQTT_PORT = int(os.environ.get("MQTT_PORT", "8883"))
MQTT_CA_FILE = os.environ.get("MQTT_CA_FILE", "")
# duree pendant laquelle le broker garde la session apres une deconnexion
MQTT_SESSION_EXPIRY = int(os.environ.get("MQTT_SESSION_EXPIRY", "3600"))
MQTT_USER = os.environ.get("MQTT_USER") or None
MQTT_PASS = os.environ.get("MQTT_PASS") or None
# mot de passe lu dans le fichier genere par le broker (volume mqtt-secrets)
MQTT_PASS_FILE = os.environ.get("MQTT_PASS_FILE")
if not MQTT_PASS and MQTT_PASS_FILE and os.path.exists(MQTT_PASS_FILE):
    with open(MQTT_PASS_FILE) as f:
        MQTT_PASS = f.read().strip() or None
MQTT_PREFIX = os.environ.get("MQTT_PREFIX", "tpiot/site").rstrip("/")


def adresse_radio() -> str:
    """Adresse IPv4 du conteneur sur le reseau « radio Thread » (option -L)."""
    reseau = ipaddress.ip_network(RADIO_SUBNET)
    sortie = subprocess.run(["ip", "-4", "-o", "addr", "show"],
                            capture_output=True, text=True, check=True).stdout
    for ligne in sortie.splitlines():
        adresse = ligne.split()[3].split("/")[0]
        if ipaddress.ip_address(adresse) in reseau:
            return adresse
    raise RuntimeError(f"aucune interface sur le reseau radio {RADIO_SUBNET}")


def log(msg: str) -> None:
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def iso_now() -> str:
    return (datetime.now(timezone.utc).isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"))
