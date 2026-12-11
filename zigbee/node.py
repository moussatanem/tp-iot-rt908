from frame import (decode, encode, encode_nwk, lire_transport_key, COORD_NWK, UNASSIGNED_NWK,
                   PROFILE_HA, PROFILE_ZDO, ENDPOINT_ZDO)
from radio import Radio
import securite
import zcl
import zdo
import json
import os
import random
import time

COORD_HOST = os.getenv("COORD_HOST", "coordinateur")
COORD_PORT = int(os.getenv("COORD_PORT", "5000"))

RENVOI_ASSOC = 2  # secondes entre deux demandes d'association
ESSAIS_REJOIN = 3  # demandes sécurisées sans réponse avant de repasser par le Trust Center
ATTENTE_CLE = 3  # secondes d'attente du Transport-Key après l'association
REPORT_PERIOD = float(os.getenv("REPORT_PERIOD", "10"))  # secondes entre deux séries de mesures
FAULT_RATE = float(os.getenv("FAULT_RATE", "0"))  # probabilité d'une valeur hors plage
DUP_RATE = float(os.getenv("DUP_RATE", "0"))  # probabilité d'une retransmission APS (doublon)
REPLAY_RATE = float(os.getenv("REPLAY_RATE", "0"))  # probabilité de rejouer une ancienne trame
TAMPER_RATE = float(os.getenv("TAMPER_RATE", "0"))  # probabilité qu'une trame soit modifiée en route
SLEEPY = os.getenv("SLEEPY", "0") == "1"  # nœud qui simule un sommeil (radio éteinte)
AWAKE_TIME = float(os.getenv("AWAKE_TIME", "3"))  # secondes d'écoute après l'envoi des mesures
SLEEP_TIME = float(os.getenv("SLEEP_TIME", "20"))  # secondes de sommeil
# toutes les N séries de mesures, le nœud renvoie une demande d'association :
# si le coordinateur a perdu sa table, il réapprend le nœud (sinon il lui redonne la même NWK)
REASSOC_PERIODES = int(os.getenv("REASSOC_PERIODES", "6"))
# « mémoire non volatile » du nœud : clé réseau, frame counters. Dans le système de fichiers
# du conteneur : elle survit à un redémarrage, pas à la recréation du conteneur.
FICHIER_ETAT = os.getenv("FICHIER_ETAT", "/var/lib/zigbee/etat.json")
# clé de lien avec le Trust Center : dérivée de l'install code s'il est fourni,
# sinon la clé globale « ZigBeeAlliance09 »
INSTALL_CODE = os.getenv("INSTALL_CODE", "")


def get_ieee_addr() -> int:
    """cette addresse sert a simuler l'IEEE addresse d'un noeud et elle est stocké dans les variables d'environnement du conteneur"""
    raw = os.getenv("IEEE_ADDR")
    if not raw:
        raise SystemExit(
            "IEEE_ADDR manquant : définir une adresse fixe par nœud "
            "(ex. IEEE_ADDR=0x00124B0000000001 dans docker-compose)."
        )
    return int(raw, 0)


class Pile:
    """État de la pile Zigbee du nœud."""

    def __init__(self, ieee):
        self.ieee = ieee
        self.nwk = UNASSIGNED_NWK
        self.cle_lien = (securite.cle_depuis_install_code(INSTALL_CODE) if INSTALL_CODE
                         else securite.CLE_LIEN_DEFAUT)
        self.cle_reseau = None
        self.seq_cle = 0
        self.fc_coord = None  # dernier frame counter reçu du coordinateur (anti-rejeu)
        self.aps_counter = 0
        self.nwk_seq = 0
        reserve = 0
        if os.path.exists(FICHIER_ETAT):
            try:
                with open(FICHIER_ETAT) as f:
                    etat = json.load(f)
                reserve = etat["fc_reserve"]
                if etat.get("cle_reseau"):
                    self.cle_reseau = bytes.fromhex(etat["cle_reseau"])
                    self.seq_cle = etat["seq_cle"]
                    self.fc_coord = etat["fc_coord"]
                print(f"État rechargé : frame counter à partir de {reserve}, "
                      f"clé réseau {'connue' if self.cle_reseau else 'inconnue'}", flush=True)
            except (ValueError, KeyError, TypeError) as e:
                print(f"État illisible, on repart de zéro : {e}", flush=True)
        self.compteur = securite.CompteurSortant(reserve, self.sauver)
        self.sauver()

    def sauver(self):
        etat = {"fc_reserve": self.compteur.reserve,
                "cle_reseau": self.cle_reseau.hex() if self.cle_reseau else None,
                "seq_cle": self.seq_cle, "fc_coord": self.fc_coord}
        os.makedirs(os.path.dirname(FICHIER_ETAT), exist_ok=True)
        with open(FICHIER_ETAT + ".tmp", "w") as f:
            json.dump(etat, f)
        os.replace(FICHIER_ETAT + ".tmp", FICHIER_ETAT)

    def oublier_cle(self):
        self.cle_reseau, self.fc_coord = None, None
        self.sauver()

    def trame(self, cluster, payload, profile=PROFILE_HA, endpoint=1, securisee=True, aps_counter=None):
        """Trame vers le coordinateur, chiffrée avec la clé réseau sauf `securisee=False`."""
        if aps_counter is None:
            aps_counter = self.aps_counter
            self.aps_counter = (self.aps_counter + 1) % 256
        self.nwk_seq = (self.nwk_seq + 1) % 256
        if securisee:
            return encode(self.ieee, self.nwk, COORD_NWK, aps_counter, cluster, payload, profile, endpoint,
                          self.nwk_seq, self.cle_reseau, self.compteur.suivant(), self.seq_cle)
        return encode(self.ieee, self.nwk, COORD_NWK, aps_counter, cluster, payload, profile, endpoint,
                      self.nwk_seq)

    def lire(self, data):
        """Décode une trame reçue. Renvoie None si elle est refusée (MIC, rejeu, ...)."""
        try:
            trame = decode(data, self.cle_reseau)
        except securite.ErreurSecurite as e:
            print(f"Trame refusée (sécurité) : {e}", flush=True)
            return None
        except ValueError as e:
            print(f"Trame invalide : {e}", flush=True)
            return None
        if trame["securise"]:
            if not securite.frame_counter_valide(self.fc_coord, trame["frame_counter"]):
                print(f"Trame rejouée refusée : frame counter {trame['frame_counter']} "
                      f"≤ {self.fc_coord}", flush=True)
                return None
            self.fc_coord = trame["frame_counter"]
            self.sauver()
        return trame


def envoyer(radio, frame):
    try:
        radio.envoyer(frame, (COORD_HOST, COORD_PORT))
    except OSError as e:
        # le nom du coordinateur peut ne pas encore être résolu
        print(f"Envoi impossible : {e}", flush=True)


def attendre_assoc_rsp(radio, pile, securisee):
    """Attend une ASSOC_RSP pendant RENVOI_ASSOC secondes. Renvoie la NWK, ou None."""
    fin = time.time() + RENVOI_ASSOC
    while time.time() < fin:
        recu = radio.recevoir(max(0.01, fin - time.time()))
        if recu is None:
            return None
        trame = pile.lire(recu[0])
        if (trame is None or trame["aps_type"] != "donnees" or trame["securise"] != securisee
                or trame["profile"] != PROFILE_ZDO or trame["cluster_id"] != zdo.ASSOC_RSP):
            continue
        try:
            statut, nwk = zdo.lire_assoc_rsp(trame["payload"])
        except ValueError as e:
            print(f"Réponse invalide : {e}", flush=True)
            continue
        if statut == zdo.STATUT_OK:
            return nwk
        print(f"Association refusée (statut {statut})", flush=True)
    return None


def attendre_cle(radio, pile):
    """Attend le Transport-Key du Trust Center. Renvoie True si la clé réseau est reçue."""
    fin = time.time() + ATTENTE_CLE
    while time.time() < fin:
        recu = radio.recevoir(max(0.01, fin - time.time()))
        if recu is None:
            return False
        trame = pile.lire(recu[0])
        if trame is None or trame["aps_type"] != "commande":
            continue
        try:
            cle, seq_cle, tc = lire_transport_key(trame["aps"], pile.cle_lien, pile.ieee)
        except (securite.ErreurSecurite, ValueError) as e:
            print(f"Transport-Key refusé : {e}", flush=True)
            continue
        # nouvelle clé : le coordinateur repart aussi de zéro pour nos frame counters
        pile.cle_reseau, pile.seq_cle, pile.fc_coord = cle, seq_cle, None
        pile.sauver()
        print(f"Clé réseau reçue du Trust Center {tc:#018x} (séquence {seq_cle})", flush=True)
        return True
    return False


def associer(radio, pile):
    """Rejoint le réseau. Avec une clé réseau déjà connue : rejoin sécurisé (trames chiffrées).
    Sinon, ou si le rejoin échoue : association en clair, puis le Trust Center envoie la clé
    réseau protégée par la clé de lien. Renvoie la NWK."""
    if pile.cle_reseau:
        for _ in range(ESSAIS_REJOIN):
            envoyer(radio, pile.trame(zdo.ASSOC_REQ, zdo.assoc_req(), PROFILE_ZDO, ENDPOINT_ZDO))
            print(f"IEEE {pile.ieee:#018x} → rejoin sécurisé", flush=True)
            nwk = attendre_assoc_rsp(radio, pile, securisee=True)
            if nwk is not None:
                return nwk
        print("Rejoin sécurisé sans réponse : nouvelle association par le Trust Center", flush=True)
        pile.oublier_cle()

    pile.nwk = UNASSIGNED_NWK
    while True:
        envoyer(radio, pile.trame(zdo.ASSOC_REQ, zdo.assoc_req(), PROFILE_ZDO, ENDPOINT_ZDO,
                                  securisee=False))
        print(f"IEEE {pile.ieee:#018x} → demande d'association envoyée", flush=True)
        nwk = attendre_assoc_rsp(radio, pile, securisee=False)
        if nwk is None:
            continue
        if attendre_cle(radio, pile):
            return nwk
        print("Pas de clé réseau reçue, nouvel essai", flush=True)


def generer_mesures(batterie):
    """Valeurs simulées : une base + du bruit. Parfois une valeur hors plage (FAULT_RATE)."""
    mesures = {
        "temperature": random.gauss(21, 0.5),
        "humidite": random.gauss(50, 2),
        "pression": random.gauss(1013, 2),
        "batterie": batterie,
    }
    if random.random() < FAULT_RATE:
        # ces valeurs sont hors plage mais rentrent quand même dans un int16
        nom, valeur = random.choice([("temperature", 100), ("pression", 1200)])
        mesures[nom] = valeur
        print(f"Défaut injecté : {nom} = {valeur}", flush=True)
    return mesures


def envoyer_mesures(radio, pile, mesures, anciennes):
    """Envoie une trame par cluster. `anciennes` garde des trames déjà émises (pour le rejeu)."""
    for nom, valeur in mesures.items():
        cluster, attr = zcl.PAR_NOM[nom]
        aps_counter = pile.aps_counter
        frame = pile.trame(cluster, zcl.report(aps_counter, cluster, {attr: valeur}))
        if random.random() < TAMPER_RATE:
            # un octet chiffré modifié en route : le MIC ne correspond plus
            altere = bytearray(frame)
            altere[-6] ^= 0xFF
            envoyer(radio, bytes(altere))
            print(f"Trame altérée injectée : {nom}, APS {aps_counter}", flush=True)
        else:
            envoyer(radio, frame)
        if random.random() < DUP_RATE:
            # retransmission APS : même compteur APS, nouvelle trame NWK (nouveau frame counter)
            envoyer(radio, pile.trame(cluster, zcl.report(aps_counter, cluster, {attr: valeur}),
                                      aps_counter=aps_counter))
            print(f"Doublon injecté : {nom}, APS {aps_counter}", flush=True)
        if anciennes and random.random() < REPLAY_RATE:
            envoyer(radio, random.choice(anciennes))
            print("Rejeu injecté : une trame déjà émise est renvoyée telle quelle", flush=True)
        anciennes.append(frame)
        del anciennes[:-20]


def repondre_lecture(radio, pile, trame, mesures):
    """Répond à un Read_Attributes avec les dernières valeurs mesurées."""
    cluster = trame["cluster_id"]
    try:
        cmd, tsn, attr_ids = zcl.lire(cluster, trame["payload"])
    except Exception as e:
        print(f"Payload ZCL invalide : {e}", flush=True)
        return
    if cmd != zcl.CMD.Read_Attributes:
        print(f"Commande ZCL ignorée : {cmd}", flush=True)
        return

    valeurs = {}
    for attr in attr_ids:
        if (cluster, attr) in zcl.ATTRIBUTS:
            valeurs[attr] = mesures[zcl.ATTRIBUTS[(cluster, attr)]["nom"]]
    # la réponse reprend le TSN de la demande pour que le coordinateur la retrouve
    envoyer(radio, pile.trame(cluster, zcl.read_rsp(tsn, cluster, attr_ids, valeurs)))
    print(f"Lecture du cluster {cluster:#06x} (TSN {tsn}) : réponse envoyée", flush=True)


def ecouter(radio, pile, mesures, duree):
    """Radio allumée pendant `duree` secondes : répond aux lectures."""
    fin = time.time() + duree
    while time.time() < fin:
        recu = radio.recevoir(max(0.01, fin - time.time()))
        if recu is None:
            continue
        trame = pile.lire(recu[0])
        if trame is None or trame["aps_type"] != "donnees" or trame["profile"] != PROFILE_HA:
            continue
        if not trame["securise"]:
            print("Commande non chiffrée ignorée", flush=True)
            continue
        repondre_lecture(radio, pile, trame, mesures)


def dormir(radio):
    print(f"Sommeil pendant {SLEEP_TIME:g} s", flush=True)
    time.sleep(SLEEP_TIME)
    # la radio était éteinte : les trames arrivées pendant le sommeil sont perdues
    perdues = 0
    while radio.recevoir(0.01) is not None:
        perdues += 1
    print(f"Réveil, {perdues} trame(s) perdue(s) pendant le sommeil", flush=True)


def main():
    pile = Pile(get_ieee_addr())
    radio = Radio()
    print(f"Nœud démarré avec IEEE {pile.ieee:#018x}{' (endormi par moments)' if SLEEPY else ''}, "
          f"clé de lien {'issue de l’install code' if INSTALL_CODE else 'globale ZigBeeAlliance09'}",
          flush=True)
    pile.nwk = associer(radio, pile)
    print(f"Associé : NWK {pile.nwk:#06x}", flush=True)

    batterie = 100
    periodes = 0
    anciennes = []
    while True:
        periodes += 1
        if periodes % REASSOC_PERIODES == 0:
            nouvelle_nwk = associer(radio, pile)
            if nouvelle_nwk != pile.nwk:
                print(f"Nouvelle NWK après ré-association : {nouvelle_nwk:#06x}", flush=True)
                pile.nwk = nouvelle_nwk
        mesures = generer_mesures(batterie)
        envoyer_mesures(radio, pile, mesures, anciennes)
        print("Mesures envoyées", flush=True)
        batterie = max(0, batterie - 0.1)
        if SLEEPY:
            ecouter(radio, pile, mesures, AWAKE_TIME)
            dormir(radio)
        else:
            ecouter(radio, pile, mesures, REPORT_PERIOD)


if __name__ == "__main__":
    main()
