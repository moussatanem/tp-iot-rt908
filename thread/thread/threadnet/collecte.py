"""Collecte a l'hote du routeur de bordure : les mesures arrivent en IPv6.

Chaque capteur (un conteneur par noeud) envoie sa mesure par un POST CoAP
confirmable vers /measure, a l'adresse OMR du routeur de bordure. La trame
traverse le maillage (6LoWPAN, routage mesh, transmission indirecte pour
l'objet endormi), le routeur de bordure la passe a Linux par wpan0, et le
serveur aiocoap de l'hote (hote.py) la recoit sur [::]:5683.

Le routeur de bordure ne publie QUE ce qu'il a recu ainsi. La mesure porte le
ML-EID du capteur (son identifiant stable) ; l'adresse source, dans le prefixe
OMR, sert a le joindre pour les interrogations. La mesure est ensuite :

* dedoublonnee par son numero de sequence (le capteur le garde dans sa flash,
  il ne repart donc pas de 0 apres un redemarrage) ;
* validee (plages du sujet) : un rejet est journalise et compte ;
* publiee sur MQTT au format commun, avec la qualite de liaison mesuree par le
  capteur (LQ 0-3 vers son parent, RSSI moyen pour un routeur).

Le routeur de bordure tient la liste des capteurs (capteurs.json) : un capteur
sans mesure depuis DELAI_PERDU_S est publie offline, puis online a son retour.
Le rappel aiocoap pose la mesure dans une file, un thread a part fait le reste.
"""

import ipaddress
import json
import os
import queue
import threading
import time

from .config import CAPTEURS_JSON, DELAI_PERDU_S, MEASURE_RESOURCE, OMR_PREFIX, log
from . import hote
from .sensor import STATS, check_measure

FENETRE_DOUBLONS = 64  # numeros de sequence retenus par capteur
METRIQUES = ("temperature", "humidity", "pressure", "battery")


class Capteurs:
    """Capteurs connus du routeur de bordure : ML-EID -> adresse OMR, etat."""

    def __init__(self, publisher):
        self.publisher = publisher
        self.verrou = threading.Lock()
        self.omrs: dict[str, str] = {}
        self.vu_le: dict[str, float] = {}
        self.en_ligne: set[str] = set()
        try:
            with open(CAPTEURS_JSON) as f:
                self.omrs = json.load(f)
        except (FileNotFoundError, ValueError):
            pass
        # apres un redemarrage : chacun a DELAI_PERDU_S pour se manifester
        maintenant = time.monotonic()
        for eid in self.omrs:
            self.vu_le[eid] = maintenant
            self.en_ligne.add(eid)
        if self.omrs:
            log(f"{len(self.omrs)} capteur(s) connu(s) recharge(s) depuis {CAPTEURS_JSON}")
        threading.Thread(target=self._surveiller, daemon=True, name="surveillance").start()

    def _sauver(self) -> None:
        tmp = CAPTEURS_JSON + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.omrs, f, indent=2)
        os.replace(tmp, CAPTEURS_JSON)

    def vu(self, eid: str, omr: str) -> None:
        with self.verrou:
            self.vu_le[eid] = time.monotonic()
            if self.omrs.get(eid) != omr:
                log(f"capteur {eid} joignable a {omr}")
                self.omrs[eid] = omr
                self._sauver()
            if eid not in self.en_ligne:
                self.en_ligne.add(eid)
                log(f"capteur {eid} en ligne")
                self.publisher.publish_status(eid, True)

    def omr(self, eid: str) -> str | None:
        with self.verrou:
            return self.omrs.get(eid)

    def _surveiller(self) -> None:
        while True:
            time.sleep(2)
            with self.verrou:
                maintenant = time.monotonic()
                for eid in list(self.en_ligne):
                    if maintenant - self.vu_le[eid] > DELAI_PERDU_S:
                        self.en_ligne.discard(eid)
                        log(f"capteur {eid} perdu : aucune mesure depuis "
                            f"{DELAI_PERDU_S:.0f}s")
                        self.publisher.publish_status(eid, False)


def lire_liaison(mesure: dict) -> dict | None:
    """Qualite de liaison envoyee par le capteur, gardee si elle est plausible."""
    liaison = {}
    lq, rssi = mesure.get("lq"), mesure.get("rssi")
    if isinstance(lq, int) and not isinstance(lq, bool) and 0 <= lq <= 3:
        liaison["lq"] = lq
    if isinstance(rssi, int) and not isinstance(rssi, bool) and -127 <= rssi <= 0:
        liaison["rssi"] = rssi
    return liaison or None


class Collecteur:
    def __init__(self, capteurs: Capteurs, publisher):
        self.capteurs = capteurs
        self.publisher = publisher
        self.omr = ipaddress.ip_network(OMR_PREFIX)
        self.file: "queue.Queue[tuple[str, bytes]]" = queue.Queue()
        self.vus: dict[str, list[int]] = {}           # ML-EID -> sequences recentes
        hote.HOTE.on_measure = self._recevoir
        threading.Thread(target=self._boucle, daemon=True, name="collecte").start()

    def _recevoir(self, source: str, brut: bytes) -> None:
        self.file.put((source, brut))

    def _boucle(self) -> None:
        while True:
            source, brut = self.file.get()
            try:
                self._traiter(source, brut)
            except Exception as exc:
                log(f"collecte: requete de {source} non traitee ({exc})")

    def _traiter(self, source: str, brut: bytes) -> None:
        if ipaddress.ip_address(source) not in self.omr:
            log(f"WARNING: POST /{MEASURE_RESOURCE} de {source}, hors du maillage, ignore")
            return
        try:
            mesure = json.loads(brut.decode("utf-8"))
            eid = str(ipaddress.IPv6Address(mesure["eid"]))
            seq = mesure["seq"]
            if not isinstance(seq, int) or isinstance(seq, bool):
                raise ValueError("seq non entier")
        except (ValueError, KeyError, TypeError, UnicodeDecodeError) as exc:
            STATS["received"] += 1
            STATS["rejected"] += 1
            log(f"WARNING: mesure illisible de {source} ({exc})")
            self.publisher.publish_stats()
            return

        self.capteurs.vu(eid, source)
        vus = self.vus.setdefault(eid, [])
        if seq in vus:
            STATS["duplicates"] += 1
            log(f"doublon ecarte: capteur {eid} seq {seq} (POST reemis)")
            self.publisher.publish_stats()
            return
        vus.append(seq)
        del vus[:-FENETRE_DOUBLONS]

        if check_measure(eid, mesure) is None:
            self.publisher.publish_measure(eid, mesure, seq, lire_liaison(mesure))
        self.publisher.publish_stats()
