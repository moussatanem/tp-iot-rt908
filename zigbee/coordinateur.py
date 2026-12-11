from frame import (decode, encode, encode_nwk, transport_key, COORD_NWK, UNASSIGNED_NWK,
                   PROFILE_HA, PROFILE_ZDO, ENDPOINT_ZDO)
from radio import Radio
import mqtt
import securite
import zcl
import zdo
import json
import os
import random
import time
from datetime import datetime

COORD_PORT = int(os.getenv("COORD_PORT", "5000"))
COORD_IEEE = 0x00124B0000000000

PERIODE_COMPTEURS = 30  # secondes entre deux affichages des compteurs
DELAI_PERDU = float(os.getenv("DELAI_PERDU", "35"))  # sans trame pendant ce délai, le nœud est perdu
DELAI_INTERRO = float(os.getenv("DELAI_INTERRO", "60"))  # au-delà, l'interrogation est expirée
RENVOI_INTERRO = 2  # secondes entre deux envois d'une lecture restée sans réponse
FICHIER_NOEUDS = os.getenv("FICHIER_NOEUDS", "/data/nodes.json")  # table des nœuds, sur un volume Docker
# interrogations en cours, sur le même volume : reprises après un redémarrage
FICHIER_INTERROS = os.getenv("FICHIER_INTERROS", "/data/interrogations.json")
# clé réseau et frame counter sortant du Trust Center, sur le même volume
FICHIER_SECURITE = os.getenv("FICHIER_SECURITE", "/data/securite.json")
# politique du Trust Center : un nœud déjà connu peut-il revenir par une association en clair
# (après une remise à zéro) ? Avec la clé de lien globale, cela permet aussi à un intrus de se
# faire passer pour lui : à désactiver en production, ou à combiner avec des install codes.
REJOIN_TC = os.getenv("REJOIN_TC", "1") == "1"
# install codes connus du Trust Center : "ieee:code,ieee:code" (code + CRC en hexadécimal)
INSTALL_CODES = os.getenv("INSTALL_CODES", "")

# table des nœuds associés :
# NOEUDS[ieee] = {"nwk", "addr", "last_seen", "dernier_aps", "en_ligne", "fc"}
# fc : dernier frame counter NWK accepté (anti-rejeu), None avant la première trame chiffrée
NOEUDS = {}
# recus et doublons comptent des trames, rejetes compte les mesures hors plage et les trames illisibles,
# securite compte les trames refusées par la couche sécurité (MIC faux, rejeu, trame non chiffrée)
COMPTEURS = {"recus": 0, "rejetes": 0, "doublons": 0, "securite": 0}
# matériel de sécurité du Trust Center, chargé ou créé au démarrage par charger_securite()
SECU = {"cle_reseau": None, "seq_cle": 0, "compteur": None}
CLES_LIEN = {}  # ieee -> clé de lien tirée de l'install code (sinon clé globale)
# interrogations en cours : INTERROS[request_id] = {"ieee", "statut", "debut", "echeance",
#                                   "dernier_envoi", "attente": {tsn: cluster}, "valeurs"}
INTERROS = {}
aps_counter = 0
zcl_tsn = 0
nwk_seq = 0


def sauvegarder_securite():
    os.makedirs(os.path.dirname(FICHIER_SECURITE), exist_ok=True)
    etat = {"cle_reseau": SECU["cle_reseau"].hex(), "seq_cle": SECU["seq_cle"],
            "fc_reserve": SECU["compteur"].reserve}
    with open(FICHIER_SECURITE + ".tmp", "w") as f:
        json.dump(etat, f, indent=2)
    os.chmod(FICHIER_SECURITE + ".tmp", 0o600)
    os.replace(FICHIER_SECURITE + ".tmp", FICHIER_SECURITE)


def charger_securite():
    """Reprend la clé réseau et le frame counter, ou tire une nouvelle clé réseau au hasard."""
    reserve = 0
    try:
        with open(FICHIER_SECURITE) as f:
            etat = json.load(f)
        SECU["cle_reseau"] = bytes.fromhex(etat["cle_reseau"])
        SECU["seq_cle"] = etat["seq_cle"]
        reserve = etat["fc_reserve"]
        print(f"Clé réseau rechargée (séquence {SECU['seq_cle']}), frame counter à partir de {reserve}",
              flush=True)
    except FileNotFoundError:
        SECU["cle_reseau"] = os.urandom(16)
        print("Nouvelle clé réseau tirée au hasard", flush=True)
    SECU["compteur"] = securite.CompteurSortant(reserve, sauvegarder_securite)
    sauvegarder_securite()

    for entree in filter(None, INSTALL_CODES.split(",")):
        ieee_hex, code = entree.strip().split(":", 1)
        CLES_LIEN[int(ieee_hex, 16)] = securite.cle_depuis_install_code(code)
    if CLES_LIEN:
        print(f"{len(CLES_LIEN)} install code(s) chargé(s)", flush=True)


def envoyer(radio, ieee_ou_addr, dst_nwk, aps_counter_, cluster, payload, profile=PROFILE_HA,
            endpoint=1, securisee=True):
    """Envoie une trame du coordinateur, chiffrée avec la clé réseau sauf `securisee=False`."""
    global nwk_seq
    nwk_seq = (nwk_seq + 1) % 256
    addr = NOEUDS[ieee_ou_addr]["addr"] if isinstance(ieee_ou_addr, int) else ieee_ou_addr
    if securisee:
        frame = encode(COORD_IEEE, COORD_NWK, dst_nwk, aps_counter_, cluster, payload, profile, endpoint,
                       nwk_seq, SECU["cle_reseau"], SECU["compteur"].suivant(), SECU["seq_cle"])
    else:
        frame = encode(COORD_IEEE, COORD_NWK, dst_nwk, aps_counter_, cluster, payload, profile, endpoint,
                       nwk_seq)
    radio.envoyer(frame, addr)


def envoyer_cle(radio, ieee, nwk, addr):
    """Transport-Key : la clé réseau, protégée au niveau APS par la clé de lien du nœud.
    La trame NWK est en clair : le nœud n'a pas encore la clé réseau."""
    global aps_counter, nwk_seq
    aps_counter += 1
    nwk_seq = (nwk_seq + 1) % 256
    cle_lien = CLES_LIEN.get(ieee, securite.CLE_LIEN_DEFAUT)
    aps = transport_key(COORD_IEEE, ieee, cle_lien, SECU["cle_reseau"], SECU["seq_cle"],
                        aps_counter, SECU["compteur"].suivant())
    radio.envoyer(encode_nwk(COORD_IEEE, COORD_NWK, nwk, aps, nwk_seq), addr)
    print(f"Transport-Key envoyé à {ieee:#018x} (clé de lien "
          f"{'de l’install code' if ieee in CLES_LIEN else 'globale'})", flush=True)


def sauvegarder_noeuds():
    """Écrit la table des nœuds (IEEE, NWK, adresse UDP) pour la retrouver après un redémarrage."""
    table = {f"{ieee:016x}": {"nwk": n["nwk"], "addr": list(n["addr"]), "fc": n["fc"]}
             for ieee, n in NOEUDS.items()}
    os.makedirs(os.path.dirname(FICHIER_NOEUDS), exist_ok=True)
    # fichier temporaire puis renommage : un arrêt pendant l'écriture ne corrompt pas la table
    with open(FICHIER_NOEUDS + ".tmp", "w") as f:
        json.dump(table, f, indent=2)
    os.replace(FICHIER_NOEUDS + ".tmp", FICHIER_NOEUDS)


def sauvegarder_interros():
    """Écrit les interrogations en cours, comme le ferait une passerelle dans sa mémoire non volatile."""
    table = {rid: {**i, "ieee": f"{i['ieee']:016x}", "attente": {str(t): c for t, c in i["attente"].items()}}
             for rid, i in INTERROS.items()}
    os.makedirs(os.path.dirname(FICHIER_INTERROS), exist_ok=True)
    with open(FICHIER_INTERROS + ".tmp", "w") as f:
        json.dump({"zcl_tsn": zcl_tsn, "interrogations": table}, f, indent=2)
    os.replace(FICHIER_INTERROS + ".tmp", FICHIER_INTERROS)


def charger_interros():
    """Reprend les interrogations en cours : les lectures sont renvoyées tout de suite, l'échéance
    reste celle d'origine (une interrogation échue pendant l'arrêt est signalée expirée)."""
    global zcl_tsn
    if not os.path.exists(FICHIER_INTERROS):
        return
    try:
        with open(FICHIER_INTERROS) as f:
            etat = json.load(f)
        for rid, i in etat["interrogations"].items():
            if int(i["ieee"], 16) not in NOEUDS:
                continue  # table des nœuds perdue : la plateforme expirera la demande
            INTERROS[rid] = {**i, "ieee": int(i["ieee"], 16), "dernier_envoi": 0,
                             "attente": {int(t): c for t, c in i["attente"].items()}}
        zcl_tsn = etat["zcl_tsn"]
    except (ValueError, KeyError, TypeError) as e:
        print(f"Interrogations illisibles, ignorées : {e}", flush=True)
        INTERROS.clear()
        return
    if INTERROS:
        print(f"{len(INTERROS)} interrogation(s) en cours reprise(s) : {', '.join(INTERROS)}", flush=True)


def charger_noeuds():
    """Recharge la table sauvegardée. Les nœuds sont supposés en ligne : s'ils se taisent, ils passeront perdus."""
    if not os.path.exists(FICHIER_NOEUDS):
        return
    try:
        with open(FICHIER_NOEUDS) as f:
            table = json.load(f)
        for ieee_hex, n in table.items():
            NOEUDS[int(ieee_hex, 16)] = {"nwk": n["nwk"], "addr": tuple(n["addr"]), "last_seen": time.time(),
                                         "dernier_aps": None, "en_ligne": True, "fc": n.get("fc")}
    except (ValueError, KeyError, TypeError) as e:
        print(f"Table des nœuds illisible, on repart de zéro : {e}", flush=True)
        NOEUDS.clear()
        return
    print(f"{len(NOEUDS)} nœud(s) rechargé(s) depuis {FICHIER_NOEUDS}", flush=True)


def changer_etat(client, ieee, en_ligne):
    NOEUDS[ieee]["en_ligne"] = en_ligne
    print(f"Nœud {ieee:#018x} {'en ligne' if en_ligne else 'perdu'}", flush=True)
    mqtt.publier_etat(client, ieee, en_ligne)


def verifier_noeuds(client):
    """Passe en « perdu » les nœuds silencieux depuis trop longtemps."""
    for ieee, noeud in NOEUDS.items():
        if noeud["en_ligne"] and time.time() - noeud["last_seen"] > DELAI_PERDU:
            changer_etat(client, ieee, False)


def simuler_lqi(ieee):
    """Qualité de liaison (0 à 255) : une base différente par nœud + du bruit."""
    base = 220 - 30 * (ieee % 4)
    return max(0, min(255, round(random.gauss(base, 5))))


def traiter_association(radio, client, trame, addr):
    """Association en clair (nouveau nœud ou rejoin par le Trust Center) : ASSOC_RSP en clair
    puis Transport-Key. Rejoin sécurisé (le nœud a déjà la clé réseau) : ASSOC_RSP chiffrée."""
    global aps_counter
    ieee = trame["src_ieee"]
    securisee = trame["securise"]

    if not securisee and ieee in NOEUDS and not REJOIN_TC:
        COMPTEURS["securite"] += 1
        print(f"Association en clair refusée : {ieee:#018x} déjà membre du réseau "
              f"(rejoin par le Trust Center désactivé)", flush=True)
        return

    if ieee in NOEUDS:
        # nœud déjà connu (ex. redémarré) : il garde la même adresse
        nwk = NOEUDS[ieee]["nwk"]
        statut = zdo.STATUT_OK
        print(f"Nœud {ieee:#018x} déjà connu, NWK {nwk:#06x}"
              f"{' (rejoin sécurisé)' if securisee else ' (association en clair)'}", flush=True)
    else:
        utilisees = {n["nwk"] for n in NOEUDS.values()}
        nwk = zdo.choisir_nwk(utilisees)
        if nwk is None:
            statut, nwk = zdo.STATUT_PLEIN, UNASSIGNED_NWK
            print(f"Plus d'adresse libre pour {ieee:#018x}", flush=True)
        else:
            statut = zdo.STATUT_OK
            print(f"Nœud {ieee:#018x} associé, NWK {nwk:#06x}", flush=True)

    if statut == zdo.STATUT_OK:
        # le nœud se ré-associe aussi périodiquement : on ne republie l'état que s'il change
        etait_en_ligne = ieee in NOEUDS and NOEUDS[ieee]["en_ligne"]
        # dernier_aps repart à None car un nœud redémarré recommence son compteur à 0.
        # Association en clair : le nœud va recevoir la clé et peut repartir d'un frame counter
        # à 0 (remise à zéro) ; rejoin sécurisé : son frame counter vient d'être vérifié.
        NOEUDS[ieee] = {"nwk": nwk, "addr": addr, "last_seen": time.time(), "dernier_aps": None,
                        "en_ligne": True, "fc": trame["frame_counter"] if securisee else None}
        sauvegarder_noeuds()
        if not etait_en_ligne:
            changer_etat(client, ieee, True)

    aps_counter += 1
    envoyer(radio, addr, nwk if securisee else UNASSIGNED_NWK, aps_counter, zdo.ASSOC_RSP,
            zdo.assoc_rsp(statut, nwk), PROFILE_ZDO, ENDPOINT_ZDO, securisee=securisee)
    if statut == zdo.STATUT_OK and not securisee:
        envoyer_cle(radio, ieee, nwk, addr)


def valider(ieee, mesures):
    """Garde les valeurs dans la plage valide, journalise et compte les autres."""
    heure = datetime.now().strftime("%H:%M:%S")
    valides = {}
    for nom, valeur in mesures.items():
        if nom not in zcl.PAR_NOM:
            continue  # ex. attribut non supporté dans une réponse de lecture
        info = zcl.ATTRIBUTS[zcl.PAR_NOM[nom]]
        texte = f"{heure} {ieee:#018x} (NWK {NOEUDS[ieee]['nwk']:#06x}) {nom} = {valeur} {info['unite']}"
        if info["min"] <= valeur <= info["max"]:
            print(texte, flush=True)
            valides[nom] = valeur
        else:
            COMPTEURS["rejetes"] += 1
            print(f"{texte} : REJETÉ, hors plage [{info['min']}, {info['max']}]", flush=True)
    return valides


def traiter_mesures(client, trame):
    """Décode un report, écarte les doublons, rejette les valeurs hors plage et publie le reste."""
    ieee = trame["src_ieee"]
    noeud = NOEUDS[ieee]
    COMPTEURS["recus"] += 1

    if trame["aps_counter"] == noeud["dernier_aps"]:
        COMPTEURS["doublons"] += 1
        print(f"Doublon écarté : {ieee:#018x}, APS {trame['aps_counter']}", flush=True)
        return
    noeud["dernier_aps"] = trame["aps_counter"]

    try:
        cmd, tsn, mesures = zcl.lire(trame["cluster_id"], trame["payload"])
    except Exception as e:
        COMPTEURS["rejetes"] += 1
        print(f"Payload ZCL invalide de {ieee:#018x} : {e}", flush=True)
        return
    if cmd == zcl.CMD.Read_Attributes_rsp:
        traiter_reponse(client, ieee, tsn, mesures)
        return
    if cmd != zcl.CMD.Report_Attributes:
        print(f"Commande ZCL ignorée de {ieee:#018x} : {cmd}", flush=True)
        return

    valides = valider(ieee, mesures)
    if valides:
        mqtt.publier_mesures(client, ieee, valides, simuler_lqi(ieee), trame["aps_counter"])


def envoyer_lecture(radio, ieee, tsn, cluster):
    """Envoie un Read_Attributes sur tous les attributs connus du cluster."""
    global aps_counter
    attrs = [attr for (c, attr) in zcl.ATTRIBUTS if c == cluster]
    aps_counter += 1
    envoyer(radio, ieee, NOEUDS[ieee]["nwk"], aps_counter, cluster, zcl.read_req(tsn, attrs))


def traiter_commande(radio, client, node_id, texte, restant=None):
    """Demande d'interrogation reçue sur MQTT : une lecture par cluster demandé.
    `restant` : durée de vie MQTT restante de la demande ; l'interrogation expire au plus tard là."""
    global zcl_tsn
    try:
        demande = json.loads(texte)
        request_id = str(demande["request_id"])[:64]
    except (ValueError, KeyError, TypeError) as e:
        print(f"Demande d'interrogation illisible pour {node_id} : {e}", flush=True)
        return
    if request_id in INTERROS:
        # QoS 1 = « au moins une fois » : le broker peut remettre une demande déjà reçue
        # (ex. coordinateur arrêté avant d'avoir acquitté). Le request_id la rend idempotente.
        print(f"Interrogation {request_id} déjà en cours : demande remise en double ignorée", flush=True)
        return

    metrics = demande.get("metrics", list(mqtt.NOMS_LOCAUX))
    if not isinstance(metrics, list) or not metrics or any(m not in mqtt.NOMS_LOCAUX for m in metrics):
        mqtt.publier_interro(client, node_id, request_id, "error", raison="mesure inconnue")
        return
    try:
        ieee = int(node_id, 16)
    except ValueError:
        ieee = None
    if ieee not in NOEUDS:
        mqtt.publier_interro(client, node_id, request_id, "error", raison="nœud inconnu")
        return

    attente = {}
    for cluster in {zcl.PAR_NOM[mqtt.NOMS_LOCAUX[m]][0] for m in metrics}:
        zcl_tsn = (zcl_tsn + 1) % 256
        attente[zcl_tsn] = cluster
        envoyer_lecture(radio, ieee, zcl_tsn, cluster)

    maintenant = time.time()
    delai = DELAI_INTERRO if restant is None else min(DELAI_INTERRO, restant)
    INTERROS[request_id] = {"ieee": ieee, "statut": "sent", "debut": maintenant,
                            "echeance": maintenant + delai, "dernier_envoi": maintenant,
                            "attente": attente, "valeurs": {}}
    sauvegarder_interros()
    print(f"Interrogation {request_id} : lecture envoyée à {ieee:#018x} (échéance dans {delai:.0f} s)",
          flush=True)
    mqtt.publier_interro(client, node_id, request_id, "sent")


def traiter_reponse(client, ieee, tsn, contenu):
    """Read_Attributes_rsp : retrouve l'interrogation grâce au TSN."""
    request_id = None
    for rid, interro in INTERROS.items():
        if interro["ieee"] == ieee and tsn in interro["attente"]:
            request_id = rid
            break
    if request_id is None:
        print(f"Réponse de lecture sans demande en cours : {ieee:#018x}, TSN {tsn}", flush=True)
        return

    interro = INTERROS[request_id]
    del interro["attente"][tsn]
    interro["valeurs"].update(valider(ieee, contenu))
    if not interro["attente"]:
        duree = time.time() - interro["debut"]
        print(f"Interrogation {request_id} réussie en {duree:.1f} s", flush=True)
        mqtt.publier_interro(client, f"{ieee:016x}", request_id, "success", mesures=interro["valeurs"])
        del INTERROS[request_id]
    sauvegarder_interros()


def verifier_interros(radio, client):
    """Renvoie les lectures sans réponse (nœud peut-être endormi) et expire les trop vieilles."""
    maintenant = time.time()
    for request_id, interro in list(INTERROS.items()):
        node_id = f"{interro['ieee']:016x}"
        if maintenant > interro["echeance"]:
            print(f"Interrogation {request_id} expirée", flush=True)
            mqtt.publier_interro(client, node_id, request_id, "timeout")
            del INTERROS[request_id]
            sauvegarder_interros()
        elif maintenant - interro["dernier_envoi"] >= RENVOI_INTERRO:
            for tsn, cluster in interro["attente"].items():
                envoyer_lecture(radio, interro["ieee"], tsn, cluster)
            interro["dernier_envoi"] = maintenant
            if interro["statut"] == "sent":
                interro["statut"] = "pending"
                sauvegarder_interros()
                print(f"Interrogation {request_id} en attente : pas de réponse de {node_id}", flush=True)
                mqtt.publier_interro(client, node_id, request_id, "pending")


def refuser(raison, addr):
    COMPTEURS["recus"] += 1
    COMPTEURS["securite"] += 1
    print(f"Trame refusée (sécurité) de {addr} : {raison}", flush=True)


def verifier_frame_counter(trame, addr):
    """Anti-rejeu : le frame counter d'un nœud doit croître strictement."""
    ieee = trame["src_ieee"]
    if ieee not in NOEUDS:
        return True  # rejoin sécurisé d'un nœud inconnu : son compteur est noté à l'association
    dernier = NOEUDS[ieee]["fc"]
    if not securite.frame_counter_valide(dernier, trame["frame_counter"]):
        refuser(f"rejeu de {ieee:#018x}, frame counter {trame['frame_counter']} ≤ {dernier}", addr)
        return False
    NOEUDS[ieee]["fc"] = trame["frame_counter"]
    sauvegarder_noeuds()
    return True


def traiter_trame(radio, client, trame, addr):
    ieee = trame["src_ieee"]

    if trame["securise"] and not verifier_frame_counter(trame, addr):
        return
    if trame["aps_type"] != "donnees":
        print(f"Commande APS ignorée de {ieee:#018x}", flush=True)
    elif trame["profile"] == PROFILE_ZDO and trame["cluster_id"] == zdo.ASSOC_REQ:
        traiter_association(radio, client, trame, addr)
    elif trame["profile"] == PROFILE_HA:
        if not trame["securise"]:
            # seule l'association peut se faire en clair : une mesure doit être chiffrée
            refuser(f"trame applicative non chiffrée de {ieee:#018x}", addr)
            return
        if ieee not in NOEUDS:
            print(f"Trame HA ignorée : nœud {ieee:#018x} inconnu", flush=True)
            return
        NOEUDS[ieee]["addr"] = addr
        NOEUDS[ieee]["last_seen"] = time.time()
        if not NOEUDS[ieee]["en_ligne"]:
            changer_etat(client, ieee, True)
        traiter_mesures(client, trame)
    else:
        print(f"Trame non gérée de {addr} : {trame}", flush=True)


def main():
    radio = Radio(COORD_PORT)
    print(f"Coordinateur en écoute sur UDP :{COORD_PORT}", flush=True)
    charger_securite()
    charger_noeuds()
    charger_interros()
    client = mqtt.connecter()
    dernier_affichage = time.time()
    while True:
        if mqtt.RECONNECTE.is_set():
            # broker (re)démarré : on republie les états, au cas où ses messages retenus seraient perdus
            mqtt.RECONNECTE.clear()
            for ieee, noeud in NOEUDS.items():
                mqtt.publier_etat(client, ieee, noeud["en_ligne"])
            mqtt.publier_compteurs(client, COMPTEURS)
        verifier_noeuds(client)
        verifier_interros(radio, client)
        while not mqtt.COMMANDES.empty():
            node_id, texte, restant, mid, qos = mqtt.COMMANDES.get()
            traiter_commande(radio, client, node_id, texte, restant)
            mqtt.acquitter(client, mid, qos)
        if time.time() - dernier_affichage >= PERIODE_COMPTEURS:
            print(f"Compteurs : {COMPTEURS}", flush=True)
            mqtt.publier_compteurs(client, COMPTEURS)
            dernier_affichage = time.time()

        recu = radio.recevoir(1)
        if recu is None:
            continue
        data, addr = recu
        try:
            trame = decode(data, SECU["cle_reseau"])
        except securite.ErreurSecurite as e:
            refuser(e, addr)
            continue
        except Exception as e:
            print(f"Trame invalide de {addr} : {e}", flush=True)
            continue
        traiter_trame(radio, client, trame, addr)


if __name__ == "__main__":
    main()
