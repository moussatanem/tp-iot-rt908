"""
Plateforme de supervision : collecteur, API d'interrogation et dashboard.

Collecteur : abonné à tous les topics tpiot/site/#, il valide chaque mesure
(format et plages), écarte les doublons et conserve les mesures valides dans
SQLite, avec l'heure de réception.

API (HTTP, port 8080) :
    GET  /                    dashboard
    GET  /api/nodes           nœuds connus, dernières valeurs, seuils d'état
    GET  /api/history         historique d'un nœud (?network=...&node_id=...)
    GET  /api/stats           compteurs de la plateforme et des réseaux
    POST /api/query           interroger un nœud : {"network": "...", "node_id": "..."}
    GET  /api/query/<id>      état d'une interrogation
    GET  /api/events          flux SSE pour le dashboard (mise à jour sans rechargement)

Une interrogation est la même requête pour tous les réseaux : la plateforme
publie {"request_id": ...} sur tpiot/site/<réseau>/cmd/<node_id>, et le
coordinateur Zigbee, le pilote Thread ou le pont LoRaWAN publie l'état sur
tpiot/site/node/<node_id>/query : sent, pending, success, timeout (ou error).

La demande porte une durée de vie MQTT 5 (Message Expiry Interval) égale au délai
d'interrogation : si le réseau est arrêté plus longtemps, le broker la jette au lieu
de la remettre trop tard. La plateforme utilise une session persistante : redémarrée,
elle reçoit les messages publiés pendant son absence. Ses interrogations sont dans SQLite.
"""

import json
import os
import queue
import re
import sqlite3
import threading
import time
import uuid
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import paho.mqtt.client as paho
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.properties import Properties

MQTT_HOST = os.getenv("MQTT_HOST", "mosquitto")
# TLS obligatoire : le broker n'écoute qu'en 8883, avec un certificat signé par la CA du
# projet ; le certificat de la CA est dans le dossier du compte (volume mqtt-secrets)
MQTT_PORT = int(os.getenv("MQTT_PORT", "8883"))
MQTT_CA_FILE = os.getenv("MQTT_CA_FILE", "/secrets/ca.crt")
MQTT_USER = os.getenv("MQTT_USER", "plateforme")
MQTT_PASS = os.getenv("MQTT_PASS", "")
MQTT_PASS_FILE = os.getenv("MQTT_PASS_FILE", "")
if not MQTT_PASS and MQTT_PASS_FILE and os.path.exists(MQTT_PASS_FILE):
    with open(MQTT_PASS_FILE) as f:
        MQTT_PASS = f.read().strip()
PREFIX = os.getenv("MQTT_PREFIX", "tpiot/site")
# durée pendant laquelle le broker garde la session de la plateforme après une déconnexion
SESSION_EXPIRY = int(os.getenv("MQTT_SESSION_EXPIRY", "3600"))
FICHIER_BASE = os.getenv("FICHIER_BASE", "/data/mesures.db")
PORT_WEB = int(os.getenv("PORT_WEB", "8080"))
DOSSIER_WEB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")

PLAGES = {
    "temperature": (-40, 60),
    "humidity": (0, 100),
    "pressure": (900, 1100),
    "battery": (0, 100),
}

# Seuils d'état et délai d'interrogation, propres à chaque réseau (secondes).
# Thread publie toutes les 4 s ; Zigbee toutes les 10 s, et le nœud endormi
# envoie une série toutes les ~23 s ; LoRaWAN toutes les 20 s (classe A :
# l'interrogation attend le prochain uplink). « en retard » au-delà de retard,
# « perdu » au-delà de perdu ou si le réseau a déclaré le nœud offline.
RESEAUX = {
    "thread": {"retard": 12, "perdu": 30, "delai_interro": 30},
    "zigbee": {"retard": 30, "perdu": 60, "delai_interro": 60},
    "lorawan": {"retard": 45, "perdu": 90, "delai_interro": 60},
}
MARGE_INTERRO = 5  # le réseau signale lui-même l'expiration ; la plateforme tranche s'il se tait
STATUTS_FINAUX = ("success", "timeout", "error")

# identifiant de nœud : adresse IEEE en hexa (Zigbee), ML-EID IPv6 (Thread) ou DevEUI (LoRaWAN)
FORMAT_ID = re.compile(r"^[0-9a-fA-F:]{1,64}$")

VERROU = threading.Lock()
NOEUDS = {}      # (network, node_id) -> dict
PILOTES = {}     # network -> "online" / "offline"
STATS_RESEAUX = {}  # network -> compteurs publiés par le coordinateur / pilote
COMPTEURS = {"recus": 0, "rejetes": 0, "doublons": 0}
INTERROS = {}    # request_id -> dict
CLIENTS_SSE = []  # une file par navigateur connecté

base = None
client_mqtt = None


# ---------------------------------------------------------------- stockage

def ouvrir_base():
    global base
    os.makedirs(os.path.dirname(FICHIER_BASE), exist_ok=True)
    base = sqlite3.connect(FICHIER_BASE, check_same_thread=False)
    base.execute("""CREATE TABLE IF NOT EXISTS mesures (
        id INTEGER PRIMARY KEY,
        network TEXT NOT NULL,
        node_id TEXT NOT NULL,
        timestamp TEXT NOT NULL,
        seq INTEGER NOT NULL,
        recu_le REAL NOT NULL,
        temperature REAL, humidity REAL, pressure REAL, battery REAL,
        link_quality TEXT,
        UNIQUE (network, node_id, seq, timestamp))""")
    base.execute("CREATE TABLE IF NOT EXISTS compteurs (nom TEXT PRIMARY KEY, valeur INTEGER)")
    base.execute("CREATE TABLE IF NOT EXISTS interrogations (request_id TEXT PRIMARY KEY, contenu TEXT)")
    base.commit()

    # interrogations en cours ou récentes : une réponse arrivée après le redémarrage est rattachée
    for (contenu,) in base.execute("SELECT contenu FROM interrogations"):
        interro = json.loads(contenu)
        INTERROS[interro["request_id"]] = interro
    if INTERROS:
        print(f"{len(INTERROS)} interrogation(s) reprise(s)", flush=True)

    # reprise après redémarrage : compteurs et dernières valeurs
    for nom, valeur in base.execute("SELECT nom, valeur FROM compteurs"):
        COMPTEURS[nom] = valeur
    for network, node_id in base.execute("SELECT DISTINCT network, node_id FROM mesures").fetchall():
        noeud = noeud_de(network, node_id)
        for metrique in PLAGES:
            ligne = base.execute(
                f"SELECT {metrique}, recu_le FROM mesures WHERE network=? AND node_id=? "
                f"AND {metrique} IS NOT NULL ORDER BY id DESC LIMIT 1", (network, node_id)).fetchone()
            if ligne:
                noeud["valeurs"][metrique] = {"valeur": ligne[0], "recu_le": ligne[1]}
                noeud["derniere_mesure"] = max(noeud["derniere_mesure"] or 0, ligne[1])
        ligne = base.execute("SELECT link_quality FROM mesures WHERE network=? AND node_id=? "
                             "AND link_quality IS NOT NULL ORDER BY id DESC LIMIT 1",
                             (network, node_id)).fetchone()
        if ligne:
            noeud["link_quality"] = json.loads(ligne[0])
    for interro in sorted(INTERROS.values(), key=lambda i: i["debut"]):
        noeud_de(interro["network"], interro["node_id"])["interrogation"] = interro["request_id"]
    print(f"Base {FICHIER_BASE} : {len(NOEUDS)} nœud(s), compteurs {COMPTEURS}", flush=True)


def sauver_interro(interro):
    base.execute("INSERT OR REPLACE INTO interrogations VALUES (?, ?)",
                 (interro["request_id"], json.dumps(interro)))
    base.commit()


def oublier_interro(request_id):
    del INTERROS[request_id]
    base.execute("DELETE FROM interrogations WHERE request_id=?", (request_id,))
    base.commit()


def compter(nom):
    COMPTEURS[nom] += 1
    base.execute("INSERT OR REPLACE INTO compteurs VALUES (?, ?)", (nom, COMPTEURS[nom]))


# ---------------------------------------------------------------- état en mémoire

def noeud_de(network, node_id):
    cle = (network, node_id)
    if cle not in NOEUDS:
        NOEUDS[cle] = {"network": network, "node_id": node_id, "status": None,
                       "derniere_mesure": None, "valeurs": {}, "link_quality": None,
                       "interrogation": None}
    return NOEUDS[cle]


def diffuser(evenement, donnees):
    """Envoie un événement à tous les dashboards connectés."""
    texte = f"event: {evenement}\ndata: {json.dumps(donnees)}\n\n"
    for file in list(CLIENTS_SSE):
        file.put(texte)


def stats():
    return {"plateforme": dict(COMPTEURS), "reseaux": STATS_RESEAUX, "pilotes": PILOTES}


# ---------------------------------------------------------------- validation

def valider_mesure(network, node_id, message):
    """Renvoie (mesure propre, None) ou (None, motif du rejet)."""
    if not isinstance(message, dict):
        return None, "message non objet JSON"
    if message.get("network") != network or message.get("node_id") != node_id:
        return None, "réseau ou identifiant différent du topic"
    try:
        datetime.fromisoformat(str(message["timestamp"]).replace("Z", "+00:00"))
    except (KeyError, ValueError):
        return None, "horodatage absent ou invalide"
    seq = message.get("seq")
    if not isinstance(seq, int) or isinstance(seq, bool):
        return None, "seq absent ou non entier"
    metriques = message.get("metrics")
    if not isinstance(metriques, dict) or not metriques:
        return None, "metrics absent"
    propres = {}
    for nom, valeur in metriques.items():
        if nom not in PLAGES:
            return None, f"mesure inconnue : {nom}"
        if not isinstance(valeur, (int, float)) or isinstance(valeur, bool):
            return None, f"{nom} non numérique"
        mini, maxi = PLAGES[nom]
        if not mini <= valeur <= maxi:
            return None, f"{nom} = {valeur} hors plage [{mini}, {maxi}]"
        propres[nom] = valeur
    # qualité de liaison facultative : on ne garde que des nombres
    # lqi (Zigbee, 0-255), rssi en dBm et snr en dB (LoRaWAN, Thread), lq (Thread, 0-3)
    liaison = message.get("link_quality")
    if isinstance(liaison, dict):
        liaison = {k: v for k, v in liaison.items()
                   if k in ("lqi", "rssi", "snr", "lq") and isinstance(v, (int, float)) and not isinstance(v, bool)}
    else:
        liaison = None
    return {"timestamp": message["timestamp"], "seq": seq, "metrics": propres,
            "link_quality": liaison or None}, None


# ---------------------------------------------------------------- traitement MQTT

def traiter_mesure(network, node_id, message):
    compter("recus")
    mesure, motif = valider_mesure(network, node_id, message)
    if mesure is None:
        compter("rejetes")
        base.commit()
        print(f"REJET {network}/{node_id} : {motif}", flush=True)
        diffuser("stats", stats())
        return

    recu_le = time.time()
    m = mesure["metrics"]
    liaison = json.dumps(mesure["link_quality"]) if mesure["link_quality"] else None
    curseur = base.execute(
        "INSERT OR IGNORE INTO mesures (network, node_id, timestamp, seq, recu_le, "
        "temperature, humidity, pressure, battery, link_quality) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (network, node_id, mesure["timestamp"], mesure["seq"], recu_le, m.get("temperature"),
         m.get("humidity"), m.get("pressure"), m.get("battery"), liaison))
    if curseur.rowcount == 0:
        # même (réseau, nœud, seq, horodatage) déjà conservé : redélivrance QoS 1
        compter("doublons")
        base.commit()
        print(f"Doublon écarté : {network}/{node_id} seq {mesure['seq']}", flush=True)
        diffuser("stats", stats())
        return
    base.commit()

    noeud = noeud_de(network, node_id)
    noeud["derniere_mesure"] = recu_le
    for nom, valeur in m.items():
        noeud["valeurs"][nom] = {"valeur": valeur, "recu_le": recu_le}
    if mesure["link_quality"]:
        noeud["link_quality"] = mesure["link_quality"]
    diffuser("noeud", noeud)
    diffuser("mesure", {"network": network, "node_id": node_id, "recu_le": recu_le, "metrics": m})
    diffuser("stats", stats())


def traiter_etat(node_id, message):
    network = message.get("network")
    statut = message.get("status")
    if network not in RESEAUX or statut not in ("online", "offline"):
        return
    noeud = noeud_de(network, node_id)
    noeud["status"] = statut
    diffuser("noeud", noeud)


def traiter_interro(node_id, message):
    request_id = message.get("request_id")
    if request_id not in INTERROS:
        return  # demande faite par quelqu'un d'autre
    interro = INTERROS[request_id]
    if interro["status"] in STATUTS_FINAUX:
        return
    statut = message.get("status")
    if statut not in ("sent", "pending", "success", "timeout", "error"):
        return
    interro["status"] = statut
    interro["maj"] = time.time()
    # la raison d'un état précédent (ex. « en file » de pending) ne vaut plus pour celui-ci
    interro["reason"] = None
    if statut == "success":
        mesure, motif = valider_mesure(interro["network"], node_id,
                                       {**message, "seq": 0})
        if mesure is None:
            interro["status"], interro["reason"] = "error", f"réponse rejetée : {motif}"
        else:
            interro["metrics"] = mesure["metrics"]
    if "reason" in message:
        interro["reason"] = str(message["reason"])[:200]
    sauver_interro(interro)
    print(f"Interrogation {request_id} : {interro['status']}", flush=True)
    diffuser("interrogation", interro)


def on_connect(client, userdata, flags, reason_code, properties):
    print(f"MQTT : connexion à {MQTT_HOST}:{MQTT_PORT} : {reason_code}"
          f"{' (session reprise)' if flags.session_present else ' (nouvelle session)'}", flush=True)
    if not reason_code.is_failure:
        # refait à chaque connexion : reprise après un redémarrage du broker
        client.subscribe(f"{PREFIX}/#", qos=1)


def on_message(client, userdata, msg):
    niveaux = msg.topic[len(PREFIX) + 1:].split("/")
    try:
        message = json.loads(msg.payload)
    except ValueError:
        message = None
    with VERROU:
        if len(niveaux) == 3 and niveaux[0] in RESEAUX and niveaux[1] == "up":
            if message is None or not FORMAT_ID.match(niveaux[2]):
                compter("recus")
                compter("rejetes")
                base.commit()
                print(f"REJET {msg.topic} : message illisible", flush=True)
                return
            traiter_mesure(niveaux[0], niveaux[2], message)
        elif not isinstance(message, dict):
            return  # ex. message retenu effacé (vide) ou healthcheck
        elif len(niveaux) == 3 and niveaux[0] == "node" and FORMAT_ID.match(niveaux[1]):
            if niveaux[2] == "status":
                traiter_etat(niveaux[1], message)
            elif niveaux[2] == "query":
                traiter_interro(niveaux[1], message)
        elif len(niveaux) == 2 and niveaux[0] in RESEAUX and niveaux[1] == "stats":
            STATS_RESEAUX[niveaux[0]] = {k: v for k, v in message.items()
                                         if k in ("received", "rejected", "duplicates",
                                                  "security_rejected")
                                         and isinstance(v, int)}
            diffuser("stats", stats())
        elif len(niveaux) == 3 and niveaux[0] in RESEAUX and niveaux[1:] == ["driver", "status"]:
            if message.get("status") in ("online", "offline"):
                PILOTES[niveaux[0]] = message["status"]
                diffuser("stats", stats())


def connecter_mqtt():
    global client_mqtt
    client_mqtt = paho.Client(paho.CallbackAPIVersion.VERSION2, client_id="plateforme",
                              protocol=paho.MQTTv5)
    client_mqtt.username_pw_set(MQTT_USER, MQTT_PASS)
    # vérifie le certificat du broker (signé par la CA du projet, nom « mosquitto ») :
    # le mot de passe ne part jamais en clair ni vers un faux broker
    client_mqtt.tls_set(ca_certs=MQTT_CA_FILE)
    client_mqtt.on_connect = on_connect
    client_mqtt.on_message = on_message
    client_mqtt.reconnect_delay_set(min_delay=1, max_delay=10)
    # session persistante (Clean Start à 0) : le broker garde l'abonnement et les messages QoS 1
    # publiés pendant un redémarrage de la plateforme, et les remet à la reconnexion
    proprietes = Properties(PacketTypes.CONNECT)
    proprietes.SessionExpiryInterval = SESSION_EXPIRY
    client_mqtt.connect_async(MQTT_HOST, MQTT_PORT, clean_start=False, properties=proprietes)
    client_mqtt.loop_start()


# ---------------------------------------------------------------- interrogation

def lancer_interro(network, node_id):
    request_id = uuid.uuid4().hex[:12]
    maintenant = time.time()
    interro = {"request_id": request_id, "network": network, "node_id": node_id,
               "status": "sent", "debut": maintenant, "maj": maintenant,
               "delai": RESEAUX[network]["delai_interro"], "metrics": None, "reason": None}
    INTERROS[request_id] = interro
    NOEUDS[(network, node_id)]["interrogation"] = request_id
    # au-delà du délai, la demande n'a plus de sens : le broker la jette si personne ne l'a prise
    proprietes = Properties(PacketTypes.PUBLISH)
    proprietes.MessageExpiryInterval = interro["delai"]
    info = client_mqtt.publish(f"{PREFIX}/{network}/cmd/{node_id}",
                               json.dumps({"request_id": request_id}), qos=1, properties=proprietes)
    if info.rc != paho.MQTT_ERR_SUCCESS:
        interro["status"], interro["reason"] = "error", "broker injoignable"
    sauver_interro(interro)
    print(f"Interrogation {request_id} : {network}/{node_id}", flush=True)
    diffuser("interrogation", interro)
    return interro


def surveiller_interros():
    """Expire les interrogations dont le réseau ne donne plus de nouvelles."""
    while True:
        time.sleep(1)
        with VERROU:
            maintenant = time.time()
            for interro in list(INTERROS.values()):
                if interro["status"] in STATUTS_FINAUX:
                    if maintenant - interro["maj"] > 600:
                        oublier_interro(interro["request_id"])
                elif maintenant - interro["debut"] > interro["delai"] + MARGE_INTERRO:
                    interro["status"], interro["maj"] = "timeout", maintenant
                    interro["reason"] = "aucune réponse du réseau"
                    sauver_interro(interro)
                    print(f"Interrogation {interro['request_id']} expirée (plateforme)", flush=True)
                    diffuser("interrogation", interro)


# ---------------------------------------------------------------- HTTP

class Api(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass  # pas de ligne de journal par requête

    def envoyer_json(self, code, donnees):
        corps = json.dumps(donnees).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(corps)))
        self.end_headers()
        self.wfile.write(corps)

    def do_GET(self):
        url = urlparse(self.path)
        if url.path in ("/", "/index.html"):
            with open(os.path.join(DOSSIER_WEB, "index.html"), "rb") as f:
                corps = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(corps)))
            self.end_headers()
            self.wfile.write(corps)
        elif url.path == "/api/nodes":
            with VERROU:
                self.envoyer_json(200, {"maintenant": time.time(), "seuils": RESEAUX,
                                        "noeuds": list(NOEUDS.values()),
                                        "interrogations": list(INTERROS.values())})
        elif url.path == "/api/stats":
            with VERROU:
                self.envoyer_json(200, stats())
        elif url.path == "/api/history":
            params = parse_qs(url.query)
            network = params.get("network", [""])[0]
            node_id = params.get("node_id", [""])[0]
            try:
                limite = max(1, min(1000, int(params.get("limit", ["200"])[0])))
            except ValueError:
                limite = 200
            with VERROU:
                lignes = base.execute(
                    "SELECT timestamp, recu_le, temperature, humidity, pressure, battery FROM mesures "
                    "WHERE network=? AND node_id=? ORDER BY id DESC LIMIT ?",
                    (network, node_id, limite)).fetchall()
            historique = [{"timestamp": l[0], "recu_le": l[1],
                           "metrics": {k: v for k, v in zip(PLAGES, l[2:]) if v is not None}}
                          for l in reversed(lignes)]
            self.envoyer_json(200, historique)
        elif url.path.startswith("/api/query/"):
            with VERROU:
                interro = INTERROS.get(url.path.split("/")[-1])
                if interro is None:
                    self.envoyer_json(404, {"erreur": "interrogation inconnue"})
                else:
                    self.envoyer_json(200, interro)
        elif url.path == "/api/events":
            self.flux_sse()
        else:
            self.envoyer_json(404, {"erreur": "introuvable"})

    def do_POST(self):
        if urlparse(self.path).path != "/api/query":
            self.envoyer_json(404, {"erreur": "introuvable"})
            return
        try:
            taille = int(self.headers.get("Content-Length", "0"))
            demande = json.loads(self.rfile.read(min(taille, 4096)))
            network = demande["network"]
            node_id = demande["node_id"]
        except (ValueError, KeyError, TypeError):
            self.envoyer_json(400, {"erreur": 'corps attendu : {"network": "...", "node_id": "..."}'})
            return
        with VERROU:
            if network not in RESEAUX or (network, node_id) not in NOEUDS:
                self.envoyer_json(404, {"erreur": "nœud inconnu"})
                return
            interro = lancer_interro(network, node_id)
            self.envoyer_json(202, interro)

    def flux_sse(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        file = queue.Queue()
        CLIENTS_SSE.append(file)
        try:
            while True:
                try:
                    texte = file.get(timeout=15)
                except queue.Empty:
                    texte = ": ping\n\n"  # garde la connexion ouverte
                self.wfile.write(texte.encode())
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            CLIENTS_SSE.remove(file)


def main():
    ouvrir_base()
    connecter_mqtt()
    threading.Thread(target=surveiller_interros, daemon=True).start()
    serveur = ThreadingHTTPServer(("0.0.0.0", PORT_WEB), Api)
    serveur.daemon_threads = True
    print(f"Dashboard et API sur le port {PORT_WEB}", flush=True)
    serveur.serve_forever()


if __name__ == "__main__":
    main()
