#!/usr/bin/env python3
"""Capteur Thread (un conteneur par noeud) — TP IoT RT908.

Le conteneur fait tourner un seul noeud OpenThread en mode simulation
(ot-cli-ftd ou ot-cli-mtd), dont la radio passe par le reseau Docker « radio
Thread » (option -L). Ce programme est le micrologiciel du capteur :

* il rejoint le reseau avec le dataset ecrit par le routeur de bordure
  (dossier partage, en lecture seule : l'equivalent d'une mise en service) ;
* il sert sa derniere mesure sur la ressource CoAP /sensor (GET a la demande) ;
* toutes les 4 s, il envoie sa mesure par un POST CoAP confirmable vers
  /measure, a l'adresse OMR du routeur de bordure, a travers le maillage ;
* il joint a la mesure son ML-EID, son numero de sequence (garde dans le volume
  du noeud, il ne repart pas de 0) et la qualite de sa liaison.

Si le processus OpenThread s'arrete, le programme sort en erreur et Docker
relance le conteneur (restart: unless-stopped). La flash du noeud est dans le
volume : il retrouve son ML-EID, l'adresse stable des interrogations.
"""

import json
import os
import random
import signal
import sys
import time

from threadnet.config import (
    DATASET_FILE,
    INJECT_INVALID_RATE,
    MEASURE_RESOURCE,
    NODE_ID,
    OT_BINARY,
    ROUTEUR_FILE,
    SED,
    SED_POLLPERIOD_MS,
    SENSOR_PERIOD_S,
    SENSOR_RESOURCE,
    STATE_DIR,
    adresse_radio,
    log,
)
from threadnet.network import (
    attendre_omr,
    attendre_rattachement,
    commande,
    demarrer_thread,
    ml_eid_of,
)
from threadnet.node import Node
from threadnet.sensor import SensorModel, make_invalid

SEQ_FILE = os.path.join(STATE_DIR, "seq.txt")
PRET_FILE = "/tmp/pret"           # healthcheck du conteneur
LIAISON_REFRESH_S = 20.0


def lire_fichier(chemin: str) -> str | None:
    try:
        with open(chemin) as f:
            return f.read().strip() or None
    except FileNotFoundError:
        return None


def attendre_fichier(chemin: str, quoi: str) -> str:
    """Attend un fichier ecrit par le routeur de bordure."""
    annonce = False
    while True:
        valeur = lire_fichier(chemin)
        if valeur:
            return valeur
        if not annonce:
            log(f"en attente du routeur de bordure ({quoi})")
            annonce = True
        time.sleep(1)


def parse_table(lignes: list[str]) -> list[dict]:
    """Table de la CLI (| a | b |) -> liste de dictionnaires."""
    entetes, lignes_table = None, []
    for ligne in lignes:
        if not ligne.startswith("|"):
            continue
        cellules = [c.strip() for c in ligne.strip().strip("|").split("|")]
        if entetes is None:
            entetes = cellules
        else:
            lignes_table.append(dict(zip(entetes, cellules)))
    return lignes_table


def qualite_liaison(n: Node, etat: str) -> dict:
    """Qualite de la liaison du capteur vers le maillage, vue par le capteur.

    Objet terminal : LQ des trames recues de son parent (commande parent, la CLI
    ne donne pas de RSSI pour un objet terminal). Routeur : la meilleure liaison
    vers un routeur voisin (table des voisins : LQ et RSSI moyen).
    """
    try:
        if etat == "child":
            out, st = n.cmd("parent")
            for ligne in out:
                if ligne.startswith("Link Quality In:"):
                    return {"lq": int(ligne.split(":")[1])}
            return {}
        out, st = n.cmd("neighbor table")
        routeurs = [v for v in parse_table(out) if v.get("Role") == "R"]
        if not routeurs:
            return {}
        meilleur = max(routeurs, key=lambda v: (int(v["LQ In"]), int(v["Avg RSSI"])))
        return {"lq": int(meilleur["LQ In"]), "rssi": int(meilleur["Avg RSSI"])}
    except (RuntimeError, ValueError, KeyError) as exc:
        log(f"qualite de liaison illisible: {exc}")
        return {}


def main() -> int:
    def _on_sigterm(signum, frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _on_sigterm)
    if os.path.exists(PRET_FILE):
        os.remove(PRET_FILE)
    radio = adresse_radio()
    log(f"capteur {NODE_ID} ({OT_BINARY}{', objet endormi' if SED else ''}), "
        f"radio simulee sur {radio}")
    dataset = attendre_fichier(DATASET_FILE, "dataset du reseau")
    # Le routeur de bordure doit etre dans le maillage avant que le capteur
    # demarre Thread : sinon un FTD qui ne trouve pas de parent forme sa propre
    # partition, dont il est le Leader, et Thread doit ensuite les fusionner.
    routeur = attendre_fichier(ROUTEUR_FILE, "adresse du routeur de bordure")

    n = Node(NODE_ID, OT_BINARY, radio)
    try:
        demarrer_thread(n, dataset, mode="-" if SED else None)
        role = attendre_rattachement(n)
        if SED:
            # le pollperiod n'est pas garde dans la flash : on le repose a chaque demarrage
            commande(n, f"pollperiod {SED_POLLPERIOD_MS}")
        eid = ml_eid_of(n)

        modele = SensorModel(NODE_ID, random.Random(1000 + NODE_ID))
        commande(n, "coap start")
        commande(n, f"coap resource {SENSOR_RESOURCE}")
        commande(n, f"coap set {modele.next_json()}")
        # l'adresse OMR vient du prefixe annonce par le routeur de bordure
        omr = attendre_omr(n)
        log(f"rattache ({role}) : ML-EID {eid}, adresse OMR {omr}, "
            f"ressource CoAP /{SENSOR_RESOURCE} servie")
        open(PRET_FILE, "w").close()

        seq = int(lire_fichier(SEQ_FILE) or 0)
        liaison, liaison_lue = {}, 0.0
        while True:
            if not n.is_alive():
                log("processus OpenThread arrete")
                return 1
            # adresse relue a chaque envoi : le routeur de bordure peut avoir redemarre
            routeur = lire_fichier(ROUTEUR_FILE) or routeur
            if time.monotonic() - liaison_lue > LIAISON_REFRESH_S:
                # un FTD rattache comme enfant devient routeur apres un delai aleatoire
                etat = n.query("state")
                if etat != role:
                    log(f"role : {role} -> {etat}")
                    role = etat
                liaison, liaison_lue = qualite_liaison(n, etat), time.monotonic()
            mesure = modele.next_measure()
            if INJECT_INVALID_RATE > 0 and random.random() < INJECT_INVALID_RATE:
                mesure = make_invalid(mesure)
                log(f"mesure hors plage injectee : {mesure}")
            # derniere mesure servie sur /sensor (interrogation a la demande)
            n.cmd("coap set " + json.dumps(mesure, separators=(",", ":")), timeout_s=3)
            seq += 1
            with open(SEQ_FILE, "w") as f:
                f.write(str(seq))
            if routeur:
                envoi = {"eid": eid, "seq": seq,
                         **{k: mesure[k] for k in ("temperature", "humidity",
                                                   "pressure", "battery")},
                         **liaison}
                texte = json.dumps(envoi, separators=(",", ":"))
                _, st = n.cmd(f"coap post {routeur} {MEASURE_RESOURCE} con {texte}",
                              timeout_s=3)
                if st != "Done":
                    log(f"envoi de la mesure {seq}: coap post -> {st}")
            time.sleep(SENSOR_PERIOD_S)
    except KeyboardInterrupt:
        log("arret demande")
        return 0
    except Exception as exc:
        log(f"ERREUR: {exc}")
        return 1
    finally:
        n.stop()


if __name__ == "__main__":
    sys.exit(main())
