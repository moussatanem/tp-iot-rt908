"""
Encodage et décodage des trames Zigbee (couches NWK et APS), avec la sécurité NWK et APS.

Trame NWK (petit-boutiste, comme sur l'air) :

    en-tête NWK, en clair (16 octets)
        frame control (2) | NWK dest (2) | NWK source (2) | rayon (1) | n° de séquence (1)
        | IEEE source (8)                                  (bit « source étendue » levé)
    si le bit sécurité est levé :
        en-tête auxiliaire (14) | trame APS chiffrée | MIC (4)
    sinon :
        trame APS en clair

Trame APS de données :
    frame control (1) | endpoint dest (1) | cluster (2) | profil (2) | endpoint source (1)
    | compteur APS (1) | charge ZCL ou ZDO

Trame APS de commande (Transport-Key) :
    frame control (1) | compteur APS (1) | en-tête auxiliaire (13) | commande chiffrée | MIC (4)

Seules l'association (MAC, avant d'avoir la clé) et le Transport-Key (protégé au niveau APS
par la clé de lien) circulent sans sécurité NWK. Tout le reste est chiffré par la clé réseau.
"""

import struct

import securite

# Les constantes

COORD_NWK      = 0x0000      # adresse du coordinateur
UNASSIGNED_NWK = 0xFFFF      # nœud pas encore associé
BROADCAST_NWK  = 0xFFFD      # broadcast (radio allumée)
PROFILE_HA     = 0x0104      # Home Automation
PROFILE_ZDO    = 0x0000      # gestion réseau
ENDPOINT_APP   = 0x01        # endpoint applicatif
ENDPOINT_ZDO   = 0x00        # endpoint ZDO
MAX_PHY_PAYLOAD = 127        # taille max d'une trame 802.15.4
MAX_FRAME_SIZE = 1024
RAYON = 30                   # nombre de sauts maximal (2 × profondeur max du réseau)

# frame control NWK
NWK_TYPE_DONNEES = 0x0000
NWK_VERSION      = 0x0002 << 2   # Zigbee PRO
NWK_SECURITE     = 0x0200        # bit 9
NWK_SOURCE_IEEE  = 0x1000        # bit 12

# frame control APS
APS_DONNEES  = 0x00
APS_COMMANDE = 0x01
APS_SECURITE = 0x20

# commandes APS
APS_CMD_TRANSPORT_KEY = 0x05
CLE_TYPE_RESEAU = 0x01  # standard network key

NWK_FORMAT = "<HHHBBQ"
NWK_TAILLE = struct.calcsize(NWK_FORMAT)
APS_FORMAT = "<BBHHBB"
APS_TAILLE = struct.calcsize(APS_FORMAT)


def encode(src_ieee, src_nwk, dst_nwk, aps_counter, cluster_id, payload,
           profile=PROFILE_HA, endpoint=ENDPOINT_APP, nwk_seq=0, cle=None, frame_counter=0, seq_cle=0):
    """Construit une trame complète. Avec `cle` (clé réseau), la trame est chiffrée et signée."""
    aps = struct.pack(APS_FORMAT, APS_DONNEES, endpoint, cluster_id, profile, endpoint,
                      aps_counter % 256) + payload
    return encode_nwk(src_ieee, src_nwk, dst_nwk, aps, nwk_seq, cle, frame_counter, seq_cle)


def encode_nwk(src_ieee, src_nwk, dst_nwk, aps, nwk_seq=0, cle=None, frame_counter=0, seq_cle=0):
    fc = NWK_TYPE_DONNEES | NWK_VERSION | NWK_SOURCE_IEEE
    if cle is not None:
        fc |= NWK_SECURITE
    en_tete = struct.pack(NWK_FORMAT, fc, dst_nwk, src_nwk, RAYON, nwk_seq % 256, src_ieee)
    if cle is None:
        return en_tete + aps
    return en_tete + securite.proteger(cle, en_tete, securite.CLE_RESEAU, frame_counter,
                                       src_ieee, aps, seq_cle)


def decode(frame, cle=None):
    """Décode une trame. Si elle est sécurisée, vérifie le MIC et déchiffre avec `cle`.

    Renvoie un dict : champs NWK (src_ieee, src_nwk, dst_nwk, securise, frame_counter, seq_cle)
    et, pour une trame APS de données, aps_counter, profile, cluster_id, endpoint, payload ;
    pour une commande APS, aps_type = "commande" et aps (trame APS brute).
    Lève ValueError si la trame est mal formée, securite.ErreurSecurite si elle est refusée."""
    if len(frame) < NWK_TAILLE:
        raise ValueError(f"trame trop courte : {len(frame)} octets, minimum {NWK_TAILLE}")
    if len(frame) > MAX_FRAME_SIZE:
        raise ValueError(f"trame trop longue : {len(frame)} octets")

    fc, dst_nwk, src_nwk, _rayon, nwk_seq, src_ieee = struct.unpack(NWK_FORMAT, frame[:NWK_TAILLE])
    if not fc & NWK_SOURCE_IEEE:
        raise ValueError("IEEE source absente de l'en-tête NWK")
    trame = {"src_ieee": src_ieee, "src_nwk": src_nwk, "dst_nwk": dst_nwk, "nwk_seq": nwk_seq,
             "securise": bool(fc & NWK_SECURITE), "frame_counter": None, "seq_cle": None}

    if trame["securise"]:
        en_tete, reste = frame[:NWK_TAILLE], frame[NWK_TAILLE:]
        _, frame_counter, ieee_aux, seq_cle, taille = securite.lire_en_tete_aux(reste)
        if ieee_aux != src_ieee:
            raise securite.ErreurSecurite("IEEE de l'en-tête auxiliaire différente de la source")
        if cle is None:
            raise securite.ErreurSecurite("trame chiffrée mais clé réseau inconnue")
        aps = securite.deproteger(cle, en_tete, reste[:taille], reste[taille:])
        trame["frame_counter"], trame["seq_cle"] = frame_counter, seq_cle
    else:
        aps = frame[NWK_TAILLE:]

    if not aps:
        raise ValueError("trame APS vide")
    if aps[0] & 0x03 == APS_COMMANDE:
        trame.update(aps_type="commande", aps=aps)
        return trame
    if len(aps) < APS_TAILLE:
        raise ValueError(f"en-tête APS trop court : {len(aps)} octets")
    _, endpoint, cluster_id, profile, _src_ep, aps_counter = struct.unpack(APS_FORMAT, aps[:APS_TAILLE])
    trame.update(aps_type="donnees", aps_counter=aps_counter, profile=profile,
                 cluster_id=cluster_id, endpoint=endpoint, payload=aps[APS_TAILLE:])
    return trame


# ------------------------------------------------------------------ Transport-Key (APS)

def transport_key(tc_ieee, dst_ieee, cle_lien, cle_reseau, seq_cle, aps_counter, frame_counter):
    """Commande APS Transport-Key : la clé réseau, chiffrée avec la key-transport key
    dérivée de la clé de lien du nœud. Renvoie la trame APS (à mettre dans une trame NWK)."""
    en_tete = struct.pack("<BB", APS_COMMANDE | APS_SECURITE, aps_counter % 256)
    commande = struct.pack("<BB", APS_CMD_TRANSPORT_KEY, CLE_TYPE_RESEAU) + cle_reseau \
        + struct.pack("<BQQ", seq_cle, dst_ieee, tc_ieee)
    return en_tete + securite.proteger(securite.cle_transport(cle_lien), en_tete,
                                       securite.CLE_TRANSPORT, frame_counter, tc_ieee, commande)


def lire_transport_key(aps, cle_lien, mon_ieee):
    """Vérifie et déchiffre un Transport-Key. Renvoie (clé réseau, n° de séquence, IEEE du TC)."""
    if len(aps) < 2 or not aps[0] & APS_SECURITE:
        raise securite.ErreurSecurite("Transport-Key non protégé")
    en_tete, reste = aps[:2], aps[2:]
    _, _, tc_ieee, _, taille = securite.lire_en_tete_aux(reste)
    commande = securite.deproteger(securite.cle_transport(cle_lien), en_tete, reste[:taille], reste[taille:])
    if len(commande) != 35 or commande[0] != APS_CMD_TRANSPORT_KEY or commande[1] != CLE_TYPE_RESEAU:
        raise ValueError("commande APS inattendue")
    seq_cle, dst_ieee, src_ieee = struct.unpack("<BQQ", commande[18:])
    if dst_ieee != mon_ieee or src_ieee != tc_ieee:
        raise securite.ErreurSecurite("Transport-Key destiné à un autre nœud")
    return commande[2:18], seq_cle, tc_ieee
