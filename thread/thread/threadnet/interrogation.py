"""Interrogation a la demande d'un noeud Thread (API commune de la plateforme).

La plateforme publie {"request_id": "..."} sur tpiot/site/thread/cmd/<ml_eid>,
avec une duree de vie MQTT egale au delai d'interrogation. L'hote du routeur
de bordure envoie un GET CoAP confirmable (aiocoap) vers l'adresse OMR du
capteur ; le routeur de bordure le route de wpan0 dans le maillage. Le pilote
publie l'etat sur
tpiot/site/node/<ml_eid>/query :

    sent     GET emis
    pending  pas de reponse au premier essai (noeud endormi ou perdu), on reessaie
    success  reponse recue, mesures jointes
    timeout  rien recu avant l'echeance
    error    demande illisible, noeud inconnu, routeur de bordure indisponible

Comme une vraie passerelle :
* l'echeance part de la demande initiale : c'est la duree de vie restante
  transmise par le broker (temps passe en file deduit), bornee par
  QUERY_TIMEOUT_S ;
* une demande arrivee pendant le demarrage du reseau attend qu'il soit pret
  (dans la limite de son echeance) au lieu d'etre refusee ;
* chaque demande acceptee est enregistree (QUERIES_JSON) AVANT son PUBACK.
  Apres un redemarrage du pilote, les demandes dont l'echeance n'est pas
  passee sont reprises ; une demande remise en double par le broker (QoS 1 =
  au moins une fois) est reconnue a son request_id.
"""

import json
import os
import threading
import time

from . import hote
from .coap import lire_reponse
from .config import (
    BR_ID,
    QUERIES_JSON,
    QUERY_TIMEOUT_S,
    log,
)

METRIQUES = ("temperature", "humidity", "pressure", "battery")
# sans reponse apres ce delai (premier ACK_TIMEOUT CoAP, au plus 3 s), etat "pending"
ATTENTE_PENDING_S = 3.0
# demandes terminees gardees en memoire pour reconnaitre une redelivrance
GARDE_TERMINEES_S = 2 * 3600


class Interrogateur:
    def __init__(self, nodes, ml_eids, omrs, publisher):
        self.nodes = nodes          # meme dict que le pilote (noeuds recrees inclus)
        self.ml_eids = ml_eids      # {id du capteur: ML-EID}
        self.omrs = omrs            # {id du noeud: adresse OMR}
        self.publisher = publisher
        # leve quand le maillage est forme et les demos terminees
        self.pret = threading.Event()
        self.verrou = threading.Lock()
        # request_id -> {"ml_eid", "echeance"} (en cours) ou {"fin"} (terminee)
        self.demandes: dict[str, dict] = {}
        self._charger()

    # --- persistance -----------------------------------------------------
    def _charger(self) -> None:
        try:
            with open(QUERIES_JSON) as f:
                self.demandes = json.load(f)
        except FileNotFoundError:
            return
        except ValueError as exc:
            log(f"{QUERIES_JSON} illisible, ignore: {exc}")
            return
        en_cours = sum(1 for d in self.demandes.values() if "fin" not in d)
        if en_cours:
            log(f"{en_cours} interrogation(s) en cours a reprendre")

    def _sauver(self) -> None:
        """Ecriture atomique : un arret brutal ne laisse pas un fichier tronque."""
        maintenant = time.time()
        for rid, d in list(self.demandes.items()):
            if "fin" in d and maintenant - d["fin"] > GARDE_TERMINEES_S:
                del self.demandes[rid]
        tmp = QUERIES_JSON + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.demandes, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, QUERIES_JSON)

    def _terminer(self, request_id: str) -> None:
        with self.verrou:
            self.demandes[request_id] = {"fin": time.time()}
            self._sauver()

    def reprendre(self) -> None:
        """Relance les interrogations enregistrees avant un redemarrage."""
        with self.verrou:
            a_reprendre = [(rid, d) for rid, d in self.demandes.items() if "fin" not in d]
        for rid, d in a_reprendre:
            log(f"interrogation {rid} reprise (echeance dans "
                f"{d['echeance'] - time.time():.0f}s)")
            threading.Thread(target=self._executer,
                             args=(d["ml_eid"], rid, d["echeance"]),
                             daemon=True, name="interrogation").start()

    # --- reception d'une demande ------------------------------------------
    def traiter(self, ml_eid: str, texte: str, restant=None, acquitter=None) -> None:
        acquitter = acquitter or (lambda: None)
        try:
            demande = json.loads(texte)
            request_id = str(demande["request_id"])[:64]
        except (ValueError, KeyError, TypeError) as exc:
            log(f"interrogation illisible pour {ml_eid}: {exc}")
            acquitter()  # inutile de la redonner
            return

        delai = QUERY_TIMEOUT_S if restant is None else min(QUERY_TIMEOUT_S, restant)
        echeance = time.time() + delai
        with self.verrou:
            deja = request_id in self.demandes
            if not deja:
                self.demandes[request_id] = {"ml_eid": ml_eid, "echeance": echeance}
                self._sauver()
        # PUBACK seulement une fois la demande enregistree
        acquitter()
        if deja:
            log(f"interrogation {request_id} deja prise en compte, ignoree")
            return
        self._executer(ml_eid, request_id, echeance)

    # --- execution ---------------------------------------------------------
    def _executer(self, ml_eid: str, request_id: str, echeance: float) -> None:
        try:
            self._executer_get(ml_eid, request_id, echeance)
        except Exception as exc:
            log(f"interrogation {request_id}: erreur {exc}")
            self.publisher.publish_query(ml_eid, request_id, "error",
                                         reason=str(exc)[:200])
        finally:
            self._terminer(request_id)

    def _executer_get(self, ml_eid: str, request_id: str, echeance: float) -> None:
        pub = self.publisher
        # reseau en cours de demarrage : la demande attend, dans la limite de son echeance
        if not self.pret.wait(timeout=max(0.0, echeance - time.time())):
            log(f"interrogation {request_id} expiree avant que le reseau soit pret")
            pub.publish_query(ml_eid, request_id, "timeout",
                              reason="reseau Thread pas pret avant l'echeance")
            return
        if time.time() >= echeance:
            pub.publish_query(ml_eid, request_id, "timeout")
            return
        cible = next((nid for nid, eid in self.ml_eids.items() if eid == ml_eid), None)
        if cible is None:
            pub.publish_query(ml_eid, request_id, "error", reason="noeud inconnu")
            return

        # le client CoAP est sur l'hote du routeur de bordure : sans lui, aucune
        # route vers le maillage
        br = self.nodes.get(BR_ID)
        if br is None or not br.is_alive():
            pub.publish_query(ml_eid, request_id, "error",
                              reason="routeur de bordure indisponible")
            return
        adresse = self.omrs.get(cible)
        if not adresse:
            pub.publish_query(ml_eid, request_id, "error",
                              reason="adresse OMR du noeud inconnue")
            return
        log(f"interrogation {request_id}: GET CoAP hote du routeur de bordure -> "
            f"noeud {cible} ({adresse})")
        pub.publish_query(ml_eid, request_id, "sent")

        # Un seul GET a la fois : aiocoap le retransmet lui-meme (RFC 7252).
        # Sans reponse apres le premier delai d'ACK, l'interrogation passe en
        # attente (objet endormi : le parent garde la trame jusqu'au poll).
        # Si l'echange expire avant l'echeance, on en relance un.
        debut = time.time()
        en_attente = False
        while time.time() < echeance:
            futur = hote.HOTE.get_futur(self.omrs.get(cible, adresse))
            while not futur.done() and time.time() < echeance:
                if not en_attente and time.time() - debut > ATTENTE_PENDING_S:
                    en_attente = True
                    log(f"interrogation {request_id} en attente (pas encore de reponse)")
                    pub.publish_query(ml_eid, request_id, "pending")
                time.sleep(0.2)
            if not futur.done():
                futur.cancel()
                break
            ok, info = lire_reponse(*futur.result())
            if ok:
                mesure = json.loads(info)
                log(f"interrogation {request_id} reussie en {time.time() - debut:.1f}s")
                pub.publish_query(ml_eid, request_id, "success",
                                  metrics={k: mesure[k] for k in METRIQUES})
                return
            if info.startswith("JSON invalide"):
                # le noeud a repondu, mais avec une mesure hors plage
                pub.publish_query(ml_eid, request_id, "error", reason=info)
                return
            log(f"interrogation {request_id}: {info}")
            if not en_attente:
                en_attente = True
                pub.publish_query(ml_eid, request_id, "pending")
            time.sleep(1.0)

        log(f"interrogation {request_id} expiree apres {time.time() - debut:.0f}s")
        pub.publish_query(ml_eid, request_id, "timeout")
