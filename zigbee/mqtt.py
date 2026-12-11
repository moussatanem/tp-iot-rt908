"""
Publication MQTT : topics et format JSON communs aux trois réseaux.

Mêmes conventions que le pilote Thread : seul le nom du réseau change dans les topics.

tpiot/site/zigbee/up/<ieee>            mesures (QoS 1)
tpiot/site/zigbee/stats                compteurs du coordinateur (QoS 1, retenu) : received, rejected,
                                       duplicates, security_rejected (MIC faux, rejeu, trame en clair)
tpiot/site/zigbee/driver/status        état du coordinateur : online / offline (QoS 1, retenu,
                                       offline publié par le broker grâce au LWT si le coordinateur disparaît)
tpiot/site/node/<ieee>/status          état du nœud : online / offline (QoS 1, retenu)
tpiot/site/zigbee/cmd/<ieee>           demande d'interrogation reçue par le coordinateur (QoS 1,
                                       avec une durée de vie MQTT 5 : Message Expiry Interval)
                                       {"request_id": "...", "metrics": ["temperature", ...]}
                                       metrics est optionnel : par défaut toutes les mesures
tpiot/site/node/<ieee>/query           état de l'interrogation (QoS 1)
                                       sent, pending, success, timeout (ou error si la demande est invalide)

Connexion en TLS (port 8883) : le coordinateur vérifie le certificat du broker avec la CA du
projet avant d'envoyer son mot de passe.

Session MQTT 5 persistante (Clean Start = 0, Session Expiry Interval) : si le coordinateur
redémarre, le broker garde son abonnement et lui remet les demandes arrivées entre-temps
(QoS 1), sauf celles dont la durée de vie est écoulée.
"""

import json
import os
import queue
import threading
from datetime import datetime, timezone

import paho.mqtt.client as paho
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.properties import Properties

MQTT_HOST = os.getenv("MQTT_HOST", "mosquitto")
# TLS : port 8883 et certificat de la CA du projet pour vérifier le broker.
# MQTT_CA_FILE vide = connexion en clair (seulement pour un broker de test local).
MQTT_PORT = int(os.getenv("MQTT_PORT", "8883"))
MQTT_CA_FILE = os.getenv("MQTT_CA_FILE", "/secrets/ca.crt")
MQTT_USER = os.getenv("MQTT_USER", "")
MQTT_PASS = os.getenv("MQTT_PASS", "")
# sinon, mot de passe lu dans le volume partagé avec le broker (généré au premier démarrage)
MQTT_PASS_FILE = os.getenv("MQTT_PASS_FILE", "")
if not MQTT_PASS and MQTT_PASS_FILE and os.path.exists(MQTT_PASS_FILE):
    with open(MQTT_PASS_FILE) as f:
        MQTT_PASS = f.read().strip()
MQTT_PREFIX = os.getenv("MQTT_PREFIX", "tpiot/site")
# durée pendant laquelle le broker garde la session (abonnement + messages en attente)
# après une déconnexion du coordinateur
SESSION_EXPIRY = int(os.getenv("MQTT_SESSION_EXPIRY", "3600"))

# nos noms -> noms du modèle commun
NOMS_COMMUNS = {"temperature": "temperature", "humidite": "humidity",
                "pression": "pressure", "batterie": "battery"}
NOMS_LOCAUX = {commun: nom for nom, commun in NOMS_COMMUNS.items()}

# demandes d'interrogation reçues : (node_id, texte JSON, durée de vie restante en s ou None, mid, qos)
# le callback MQTT tourne dans un autre thread, la boucle du coordinateur vide cette file
COMMANDES = queue.Queue()
# levé à chaque connexion au broker : la boucle du coordinateur republie alors les états
RECONNECTE = threading.Event()


def on_connect(client, userdata, flags, reason_code, properties):
    print(f"MQTT : connexion à {MQTT_HOST}:{MQTT_PORT} : {reason_code}"
          f"{' (session reprise)' if flags.session_present else ' (nouvelle session)'}", flush=True)
    if reason_code.is_failure:
        return
    # abonnement refait à chaque connexion, donc aussi après un redémarrage du broker
    client.subscribe(f"{MQTT_PREFIX}/zigbee/cmd/+", qos=1)
    publier(client, "zigbee/driver/status", "driver", {"status": "online"}, retain=True)
    RECONNECTE.set()


def on_message(client, userdata, msg):
    node_id = msg.topic.split("/")[-1]
    # le broker transmet la durée de vie qui reste au message (temps passé en file déduit)
    restant = getattr(msg.properties, "MessageExpiryInterval", None) if msg.properties else None
    COMMANDES.put((node_id, msg.payload.decode("utf-8", errors="replace"), restant, msg.mid, msg.qos))


def on_disconnect(client, userdata, flags, reason_code, properties):
    print(f"MQTT : déconnecté ({reason_code})", flush=True)


def connecter():
    client = paho.Client(paho.CallbackAPIVersion.VERSION2, client_id="zigbee-coordinateur",
                         protocol=paho.MQTTv5,
                         # PUBACK envoyé par acquitter(), une fois la demande traitée et enregistrée :
                         # si le coordinateur s'arrête avant, le broker la remet à la reconnexion
                         manual_ack=True)
    if MQTT_USER:
        client.username_pw_set(MQTT_USER, MQTT_PASS)
    if MQTT_CA_FILE:
        # chiffrement et authentification du broker (certificat signé par la CA, nom vérifié)
        client.tls_set(ca_certs=MQTT_CA_FILE)
    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.on_message = on_message
    # message publié par le broker à notre place si la connexion est perdue sans déconnexion propre
    lwt = {"network": "zigbee", "node_id": "driver", "status": "offline", "source": "lwt"}
    client.will_set(f"{MQTT_PREFIX}/zigbee/driver/status", json.dumps(lwt, separators=(",", ":")),
                    qos=1, retain=True)
    # nouvel essai de connexion au plus toutes les 10 s (120 s par défaut)
    client.reconnect_delay_set(min_delay=1, max_delay=10)
    # connexion en arrière-plan : le coordinateur démarre même si le broker est absent
    # session persistante : Clean Start à 0 à chaque connexion, y compris les reconnexions
    proprietes = Properties(PacketTypes.CONNECT)
    proprietes.SessionExpiryInterval = SESSION_EXPIRY
    client.connect_async(MQTT_HOST, MQTT_PORT, clean_start=False, properties=proprietes)
    client.loop_start()
    return client


def acquitter(client, mid, qos):
    """Acquitte une demande reçue (QoS 1), après son traitement."""
    if qos > 0:
        client.ack(mid, qos)


def publier(client, topic, node_id, contenu, retain=False):
    """Ajoute les champs communs et publie en JSON."""
    maintenant = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    message = {"network": "zigbee", "node_id": node_id,
               "timestamp": maintenant.replace("+00:00", "Z")}
    message.update(contenu)
    client.publish(f"{MQTT_PREFIX}/{topic}", json.dumps(message, separators=(",", ":")), qos=1, retain=retain)


def publier_mesures(client, ieee, mesures, lqi, seq):
    node_id = f"{ieee:016x}"
    publier(client, f"zigbee/up/{node_id}", node_id, {
        "metrics": {NOMS_COMMUNS[nom]: valeur for nom, valeur in mesures.items()},
        "link_quality": {"lqi": lqi},
        "seq": seq,
    })


def publier_etat(client, ieee, en_ligne):
    node_id = f"{ieee:016x}"
    publier(client, f"node/{node_id}/status", node_id,
            {"status": "online" if en_ligne else "offline"}, retain=True)


def publier_compteurs(client, compteurs):
    publier(client, "zigbee/stats", "driver", {
        "received": compteurs["recus"],
        # les trames refusées par la couche sécurité sont aussi des rejets ; leur détail à part
        "rejected": compteurs["rejetes"] + compteurs["securite"],
        "duplicates": compteurs["doublons"],
        "security_rejected": compteurs["securite"],
    }, retain=True)


def publier_interro(client, node_id, request_id, statut, mesures=None, raison=None):
    contenu = {"request_id": request_id, "status": statut}
    if mesures is not None:
        contenu["metrics"] = {NOMS_COMMUNS[nom]: valeur for nom, valeur in mesures.items()}
    if raison is not None:
        contenu["reason"] = raison
    publier(client, f"node/{node_id}/query", node_id, contenu)
