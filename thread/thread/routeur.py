#!/usr/bin/env python3
"""Routeur de bordure Thread (son propre conteneur) — TP IoT RT908.

Comme un OTBR : ot-cli en version POSIX pilote un RCP simule (ot-rcp), branche
sur la radio Thread simulee (reseau Docker « radio Thread », option -L), et cree
l'interface wpan0 dans le Linux du conteneur. C'est le seul noeud Thread relie
au broker MQTT, comme le coordinateur Zigbee ou le pont LoRaWAN.

* il forme le reseau : au premier demarrage il tire un dataset (cle reseau,
  canal, PAN ID...) et l'ecrit dans le dossier partage, lu par les capteurs ;
* il annonce le prefixe OMR : chaque capteur s'y donne une adresse routable ;
* il ecrit son adresse OMR dans le dossier partage : les capteurs y envoient
  leurs mesures (POST CoAP /measure, serveur aiocoap sur [::]:5683) ;
* il publie sur MQTT ce qu'il a recu (validation, dedoublonnage, qualite de
  liaison), et l'etat de chaque capteur (offline apres 20 s sans mesure) ;
* il execute les interrogations : GET CoAP /sensor vers l'adresse OMR du capteur.

Si le processus OpenThread s'arrete, le programme sort en erreur et Docker
relance le conteneur. La flash du noeud et la liste des capteurs sont dans son
volume.
"""

import os
import signal
import sys
import time

from threadnet.collecte import Capteurs, Collecteur
from threadnet.config import (
    DATASET_FILE,
    LOG_DIR,
    NODE_ID,
    RESEAU_DIR,
    ROUTEUR_FILE,
    STATE_DIR,
    adresse_radio,
    log,
)
from threadnet.hote import demarrer_hote
from threadnet.interrogation import Interrogateur
from threadnet.mqtt_publisher import MqttPublisher
from threadnet.network import (
    attendre_omr,
    attendre_rattachement,
    commande,
    demarrer_thread,
    setup_border_router,
)
from threadnet.node import Node


def ecrire(chemin: str, texte: str) -> None:
    """Ecriture atomique : un capteur ne lit jamais un fichier a moitie ecrit."""
    tmp = chemin + ".tmp"
    with open(tmp, "w") as f:
        f.write(texte + "\n")
    os.replace(tmp, chemin)


def main() -> int:
    def _on_sigterm(signum, frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _on_sigterm)
    os.makedirs(STATE_DIR, exist_ok=True)
    os.makedirs(LOG_DIR, exist_ok=True)
    os.makedirs(RESEAU_DIR, exist_ok=True)
    # l'adresse n'est republiee qu'une fois le routeur de bordure pret : elle
    # sert aussi de healthcheck au conteneur
    if os.path.exists(ROUTEUR_FILE):
        os.remove(ROUTEUR_FILE)

    # MQTT et CoAP des le demarrage : une demande d'interrogation recue pendant
    # la formation du reseau attend qu'il soit pret, dans la limite de son echeance
    publisher = MqttPublisher()
    demarrer_hote()
    capteurs = Capteurs(publisher)
    Collecteur(capteurs, publisher)
    interrogateur = Interrogateur(capteurs, publisher)
    publisher.on_command = interrogateur.traiter
    publisher.start()
    interrogateur.reprendre()

    radio = adresse_radio()
    log(f"routeur de bordure (noeud {NODE_ID}), radio simulee sur {radio}")
    br = Node(NODE_ID, "ot-cli", radio, rcp="ot-rcp")
    interrogateur.routeur = br
    try:
        try:
            with open(DATASET_FILE) as f:
                dataset = f.read().strip()
            log("dataset du reseau recharge")
        except FileNotFoundError:
            commande(br, "dataset init new")
            commande(br, "dataset commit active")
            dataset = commande(br, "dataset active -x")[0].strip()
            ecrire(DATASET_FILE, dataset)
            log(f"nouveau reseau : dataset tire au hasard ({len(dataset) // 2} octets)")
        demarrer_thread(br, dataset)
        role = attendre_rattachement(br)
        setup_border_router(br)
        omr = attendre_omr(br)
        ecrire(ROUTEUR_FILE, omr)
        interrogateur.pret.set()
        log(f"routeur de bordure pret ({role}) : adresse OMR {omr}, "
            f"/measure sur wpan0, interrogations acceptees")

        while br.is_alive():
            time.sleep(2)
        log("processus OpenThread arrete")
        return 1
    except KeyboardInterrupt:
        log("arret demande")
        return 0
    except Exception as exc:
        log(f"ERREUR: {exc}")
        return 1
    finally:
        publisher.close()
        br.stop()


if __name__ == "__main__":
    sys.exit(main())
