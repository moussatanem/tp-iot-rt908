"""Publication MQTT : mesures au format du modele commun + etat des noeuds.

Le pilote ne depend JAMAIS du broker : s'il est absent, la connexion est
retentee en arriere-plan et le reseau Thread continue de tourner.

Connexion comme une vraie passerelle :
* TLS (port 8883) : le certificat du broker est verifie avec la CA du projet
  avant l'envoi du mot de passe ;
* MQTT 5, session persistante (Clean Start a 0, Session Expiry Interval) : le
  broker garde l'abonnement et les demandes d'interrogation publiees pendant un
  arret du pilote, et transmet leur duree de vie restante ;
* acquittement manuel : le PUBACK d'une demande ne part qu'une fois la demande
  enregistree (interrogation.py). Si le pilote s'arrete avant, le broker la
  remet a la reconnexion.
"""

import json
import threading

from .config import (
    MQTT_CA_FILE,
    MQTT_HOST,
    MQTT_PASS,
    MQTT_PORT,
    MQTT_PREFIX,
    MQTT_SESSION_EXPIRY,
    MQTT_USER,
    iso_now,
    log,
)
from .sensor import STATS

METRIQUES = ("temperature", "humidity", "pressure", "battery")


class MqttPublisher:
    def __init__(self):
        self.client = None
        # fonction appelee pour chaque demande d'interrogation recue sur
        # thread/cmd/<ml_eid> : on_command(ml_eid, texte_json, restant_s, acquitter)
        self.on_command = None
        self._state = "init"
        try:
            import paho.mqtt.client as mqtt
        except ImportError:
            log("MQTT indisponible: paho-mqtt absent "
                "(lancer avec ~/venvs/tp-iot/bin/python)")
            return
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                                  client_id="thread-driver",
                                  protocol=mqtt.MQTTv5,
                                  manual_ack=True)
        if MQTT_USER:
            self.client.username_pw_set(MQTT_USER, MQTT_PASS)
        if MQTT_CA_FILE:
            self.client.tls_set(ca_certs=MQTT_CA_FILE)
        self.client.reconnect_delay_set(min_delay=1, max_delay=30)
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.on_message = self._on_message
        # LWT du pilote : si le conteneur meurt brutalement (kill, OOM, crash),
        # le broker publie "offline" sur ce topic retenu. Les statuts par noeud
        # sont publies explicitement : un seul client MQTT ne peut porter qu'un
        # seul testament, donc le LWT couvre la tranche Thread entiere.
        self.driver_topic = f"{MQTT_PREFIX}/thread/driver/status"
        self.client.will_set(
            self.driver_topic,
            json.dumps({"network": "thread", "node_id": "driver",
                        "status": "offline", "source": "lwt"},
                       separators=(",", ":")),
            qos=1, retain=True,
        )

    def start(self) -> None:
        """Connexion, une fois on_command pose : une demande en file dans la
        session persistante peut arriver des la connexion."""
        if self.client is None:
            return
        from paho.mqtt.packettypes import PacketTypes
        from paho.mqtt.properties import Properties
        proprietes = Properties(PacketTypes.CONNECT)
        proprietes.SessionExpiryInterval = MQTT_SESSION_EXPIRY
        self.client.connect_async(MQTT_HOST, MQTT_PORT, keepalive=30,
                                  clean_start=False, properties=proprietes)
        self.client.loop_start()
        log(f"MQTT: connexion {'TLS ' if MQTT_CA_FILE else ''}vers "
            f"{MQTT_HOST}:{MQTT_PORT} (prefixe {MQTT_PREFIX})")

    def _on_connect(self, client, userdata, flags, reason_code, properties=None):
        if reason_code.is_failure:
            log(f"MQTT: connexion refusee ({reason_code})")
            return
        self._state = "up"
        # abonnement refait a chaque connexion (redemarrage du broker)
        client.subscribe(f"{MQTT_PREFIX}/thread/cmd/+", qos=1)
        # Reecrit le statut retenu en "online" : efface le LWT "offline" laisse
        # par une mort precedente, y compris apres une reconnexion.
        self._publish(self.driver_topic, {
            "network": "thread",
            "node_id": "driver",
            "status": "online",
            "timestamp": iso_now(),
        }, retain=True)
        self.publish_stats()
        log(f"MQTT: connecte a {MQTT_HOST}:{MQTT_PORT} "
            f"({'session reprise' if flags.session_present else 'nouvelle session'})")

    def _on_disconnect(self, client, userdata, flags, reason_code, properties=None):
        if self._state != "down":
            self._state = "down"
            log("MQTT: deconnecte (reprise automatique en arriere-plan)")

    def _on_message(self, client, userdata, msg):
        def acquitter():
            if msg.qos > 0:
                client.ack(msg.mid, msg.qos)

        if self.on_command is None:
            acquitter()
            return
        ml_eid = msg.topic.split("/")[-1]
        texte = msg.payload.decode("utf-8", errors="replace")
        # duree de vie restante de la demande (temps passe en file deduit)
        restant = getattr(msg.properties, "MessageExpiryInterval", None) \
            if msg.properties else None
        # un GET CoAP peut durer jusqu'a 30 s : on ne bloque pas la boucle MQTT
        threading.Thread(target=self.on_command,
                         args=(ml_eid, texte, restant, acquitter),
                         daemon=True, name="interrogation").start()

    def _publish(self, topic: str, payload: dict, retain: bool = False) -> None:
        if self.client is None:
            return
        try:
            self.client.publish(topic,
                                json.dumps(payload, separators=(",", ":")),
                                qos=1, retain=retain)
        except Exception as exc:
            log(f"MQTT: publication {topic} impossible: {exc}")

    def publish_measure(self, ml_eid: str, measure: dict, seq: int,
                        link_quality: dict | None = None) -> None:
        """Mesure recue par le routeur de bordure ; seq = celui du capteur."""
        payload = {
            "network": "thread",
            "node_id": ml_eid,
            "timestamp": iso_now(),
            "metrics": {k: measure[k] for k in METRIQUES},
            "seq": seq,
        }
        if link_quality:
            payload["link_quality"] = link_quality
        self._publish(f"{MQTT_PREFIX}/thread/up/{ml_eid}", payload)

    def publish_status(self, ml_eid: str, online: bool) -> None:
        self._publish(f"{MQTT_PREFIX}/node/{ml_eid}/status", {
            "network": "thread",
            "node_id": ml_eid,
            "status": "online" if online else "offline",
            "timestamp": iso_now(),
        }, retain=True)

    def publish_stats(self) -> None:
        self._publish(f"{MQTT_PREFIX}/thread/stats", {
            "network": "thread",
            "node_id": "driver",
            "timestamp": iso_now(),
            "received": STATS["received"],
            "rejected": STATS["rejected"],
            "duplicates": STATS["duplicates"],
        }, retain=True)

    def publish_query(self, ml_eid: str, request_id: str, status: str,
                      metrics: dict | None = None,
                      reason: str | None = None) -> None:
        """Etat d'une interrogation : sent, pending, success, timeout, error."""
        payload = {
            "network": "thread",
            "node_id": ml_eid,
            "timestamp": iso_now(),
            "request_id": request_id,
            "status": status,
        }
        if metrics is not None:
            payload["metrics"] = metrics
        if reason is not None:
            payload["reason"] = reason
        self._publish(f"{MQTT_PREFIX}/node/{ml_eid}/query", payload)

    def close(self) -> None:
        if self.client is None:
            return
        try:
            self.client.loop_stop()
            self.client.disconnect()
        except Exception:
            pass
