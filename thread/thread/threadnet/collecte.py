"""Collecte a l'hote du routeur de bordure : les mesures arrivent en IPv6.

Chaque capteur envoie sa mesure par un POST CoAP confirmable vers la ressource
/measure, a l'adresse OMR du routeur de bordure (noeud 5). La trame traverse le
maillage (6LoWPAN, routage mesh, transmission indirecte pour l'objet endormi),
le routeur de bordure la passe a Linux par wpan0, et le serveur aiocoap de
l'hote (hote.py) la recoit sur [::]:5683.

Le pilote ne publie QUE ce qu'il a recu ainsi. L'identite du capteur vient de
l'adresse IPv6 source (son adresse OMR), pas du contenu ; elle est ensuite
publiee sous son ML-EID, l'identifiant stable du modele commun. La mesure est
ensuite :

* validee (plages du sujet) : un rejet est journalise et compte ;
* dedoublonnee par son numero de sequence : aiocoap ecarte deja les
  retransmissions d'un meme message (Message ID), mais un capteur relance ou un
  ACK perdu juste avant une relance peut encore faire arriver deux fois la meme
  mesure ;
* completee par la qualite de liaison du capteur (RSSI moyen et LQ 0-3), lue
  dans la table des voisins de son parent (objet terminal) ou du routeur de
  bordure (routeur) : c'est le recepteur qui mesure la liaison ;
* publiee sur MQTT au format commun.

Le rappel tourne dans la boucle d'aiocoap : il pose la mesure dans une file,
un thread a part fait le reste (lire la table des voisins prend du temps).
"""

import json
import queue
import threading
import time

from .config import (
    BR_ID,
    LINK_QUALITY_REFRESH_S,
    MEASURE_RESOURCE,
    SENSOR_IDS,
    log,
)
from . import hote
from .network import omr_of
from .node import Node
from .sensor import STATS, check_measure

FENETRE_DOUBLONS = 64  # numeros de sequence retenus par capteur


def parse_neighbor_table(lines: list[str]) -> dict[int, dict]:
    """Table des voisins de la CLI -> {rloc16: {"rssi": avg, "lq": lq_in}}."""
    entetes = None
    voisins = {}
    for ligne in lines:
        if not ligne.startswith("|"):
            continue
        cellules = [c.strip() for c in ligne.strip().strip("|").split("|")]
        if entetes is None:
            entetes = cellules
            continue
        try:
            rloc = int(cellules[entetes.index("RLOC16")], 16)
            voisins[rloc] = {"rssi": int(cellules[entetes.index("Avg RSSI")]),
                             "lq": int(cellules[entetes.index("LQ In")])}
        except (ValueError, IndexError):
            continue
    return voisins


class Collecteur:
    def __init__(self, nodes: dict[int, Node], ml_eids: dict[int, str],
                 omrs: dict[int, str], publisher):
        self.nodes = nodes        # meme dict que le pilote (noeuds recrees inclus)
        self.ml_eids = ml_eids    # {id capteur: ML-EID}, mis a jour par la supervision
        self.omrs = omrs          # {id noeud: adresse OMR}, idem
        self.publisher = publisher
        self.file: "queue.Queue[tuple[str, bytes]]" = queue.Queue()
        self.vus: dict[str, list[int]] = {}           # ML-EID -> sequences recentes
        self.liaisons: dict[int, tuple[float, dict | None]] = {}  # id -> (epoch, lq)
        self.relu_le = 0.0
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

    def _capteur_de(self, source: str) -> int | None:
        capteur = next((nid for nid in SENSOR_IDS
                        if self.omrs.get(nid) and hote.normaliser(self.omrs[nid]) == source),
                       None)
        if capteur is None and time.monotonic() - self.relu_le > 10:
            # adresse OMR changee (noeud relance) : on relit celles des capteurs
            self.relu_le = time.monotonic()
            for nid in SENSOR_IDS:
                n = self.nodes.get(nid)
                if n is not None and n.is_alive():
                    a = omr_of(n)
                    if a:
                        self.omrs[nid] = a
                        if hote.normaliser(a) == source:
                            capteur = nid
        return capteur

    def _traiter(self, source: str, brut: bytes) -> None:
        capteur = self._capteur_de(source)
        if capteur is None:
            # pas un capteur du reseau : rien n'est publie pour une source inconnue
            log(f"WARNING: POST /{MEASURE_RESOURCE} d'une source inconnue {source}, ignore")
            return
        addr = self.ml_eids[capteur]
        try:
            mesure = json.loads(brut.decode("utf-8"))
            seq = mesure["seq"]
            if not isinstance(seq, int) or isinstance(seq, bool):
                raise ValueError("seq non entier")
        except (ValueError, KeyError, TypeError, UnicodeDecodeError) as exc:
            STATS["received"] += 1
            STATS["rejected"] += 1
            log(f"WARNING: mesure illisible de {addr} ({exc})")
            self.publisher.publish_stats()
            return

        vus = self.vus.setdefault(addr, [])
        if seq in vus:
            STATS["duplicates"] += 1
            log(f"doublon ecarte: noeud {capteur} seq {seq} (POST reemis)")
            self.publisher.publish_stats()
            return
        vus.append(seq)
        del vus[:-FENETRE_DOUBLONS]

        if check_measure(addr, mesure) is None:
            self.publisher.publish_measure(addr, mesure, seq, self.qualite_liaison(capteur))
        self.publisher.publish_stats()

    # --- qualite de liaison ----------------------------------------------
    def qualite_liaison(self, nid: int) -> dict | None:
        lue_le, lq = self.liaisons.get(nid, (0.0, None))
        if time.monotonic() - lue_le < LINK_QUALITY_REFRESH_S:
            return lq
        try:
            lq = self._lire_liaison(nid)
        except Exception as exc:
            log(f"qualite de liaison du noeud {nid} illisible: {exc}")
            lq = None
        self.liaisons[nid] = (time.monotonic(), lq)
        return lq

    def _rloc16(self, nid: int) -> int:
        return int(self.nodes[nid].query("rloc16"), 16)

    def _lire_liaison(self, nid: int) -> dict | None:
        """RSSI moyen et LQ de la liaison du capteur, vus par son voisin amont."""
        rloc = self._rloc16(nid)
        if rloc & 0x01FF:
            # objet terminal : son parent est le routeur de meme Router ID
            parent = rloc & 0xFC00
            amont = next((i for i, n in list(self.nodes.items())
                          if i != nid and n.is_alive() and self._rloc16(i) == parent), None)
        else:
            # routeur : lien direct avec le routeur de bordure
            amont = BR_ID
        if amont is None or not self.nodes[amont].is_alive():
            return None
        out, st = self.nodes[amont].cmd("neighbor table")
        if st != "Done":
            return None
        return parse_neighbor_table(out).get(rloc)
