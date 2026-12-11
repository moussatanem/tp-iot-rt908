"""
Sécurité Zigbee (spécification Zigbee PRO, chapitre 4 et annexes A/B).

- CCM* avec AES-128 : chiffrement + MIC de 4 octets (niveau de sécurité 5, ENC-MIC-32).
- Nonce de 13 octets : IEEE source (8) | frame counter (4) | security control (1).
- En-tête auxiliaire : security control | frame counter | IEEE source | [n° de séquence de clé].
- Le niveau de sécurité est mis à 0 dans l'en-tête transmis : le récepteur le remplace
  par le niveau du réseau (5) avant de vérifier le MIC (règle de la spec depuis Zigbee 2007).
- Hachage Matyas-Meyer-Oseas (AES-MMO) et HMAC dérivé, pour :
  * la clé de transport (key-transport key) = HMAC(clé de lien, 0x00) ;
  * la clé de lien tirée d'un install code = MMO(install code + CRC).

Tout est en petit-boutiste, comme sur l'air.
"""

import struct

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESCCM

# clé de lien globale du Trust Center définie par l'alliance Zigbee (« ZigBeeAlliance09 »)
CLE_LIEN_DEFAUT = b"ZigBeeAlliance09"

NIVEAU_RESEAU = 5  # ENC-MIC-32 : niveau imposé par Zigbee PRO
TAILLE_MIC = 4

# identifiants de clé (bits 3-4 du security control)
CLE_DONNEES = 0x00      # clé de lien (data key)
CLE_RESEAU = 0x01       # clé réseau
CLE_TRANSPORT = 0x02    # key-transport key
CLE_CHARGEMENT = 0x03   # key-load key

NONCE_ETENDU = 0x20     # bit 5 : l'IEEE source est présente dans l'en-tête auxiliaire


class ErreurSecurite(ValueError):
    """Trame refusée par la couche sécurité (MIC faux, rejeu, clé inconnue...)."""


def security_control(id_cle, niveau=NIVEAU_RESEAU):
    return niveau | (id_cle << 3) | NONCE_ETENDU


def nonce(ieee_source, frame_counter, sec_ctrl):
    return struct.pack("<QIB", ieee_source, frame_counter, sec_ctrl)


def en_tete_aux(sec_ctrl, frame_counter, ieee_source, seq_cle=None):
    """En-tête auxiliaire tel qu'il est transmis (niveau à 0)."""
    aux = struct.pack("<BIQ", sec_ctrl & ~0x07, frame_counter, ieee_source)
    if seq_cle is not None:
        aux += struct.pack("<B", seq_cle)
    return aux


def lire_en_tete_aux(donnees):
    """Renvoie (sec_ctrl reçu, frame counter, IEEE source, n° de clé ou None, taille lue)."""
    if len(donnees) < 13:
        raise ErreurSecurite("en-tête auxiliaire tronqué")
    sec_ctrl, frame_counter, ieee = struct.unpack("<BIQ", donnees[:13])
    if not sec_ctrl & NONCE_ETENDU:
        raise ErreurSecurite("nonce étendu attendu")
    id_cle = (sec_ctrl >> 3) & 0x03
    if id_cle == CLE_RESEAU:
        if len(donnees) < 14:
            raise ErreurSecurite("numéro de séquence de clé absent")
        return sec_ctrl, frame_counter, ieee, donnees[13], 14
    return sec_ctrl, frame_counter, ieee, None, 13


def proteger(cle, en_tete, id_cle, frame_counter, ieee_source, charge, seq_cle=None):
    """Chiffre `charge` et calcule le MIC sur en-tête + en-tête auxiliaire + charge.
    Renvoie en-tête auxiliaire (transmis) + charge chiffrée + MIC."""
    sec_ctrl = security_control(id_cle)
    aux_reel = struct.pack("<B", sec_ctrl) + en_tete_aux(sec_ctrl, frame_counter, ieee_source, seq_cle)[1:]
    chiffre = AESCCM(cle, tag_length=TAILLE_MIC).encrypt(
        nonce(ieee_source, frame_counter, sec_ctrl), charge, en_tete + aux_reel)
    return en_tete_aux(sec_ctrl, frame_counter, ieee_source, seq_cle) + chiffre


def deproteger(cle, en_tete, aux_transmis, chiffre):
    """Vérifie le MIC et déchiffre. `aux_transmis` est l'en-tête auxiliaire reçu (niveau à 0)."""
    sec_ctrl = (aux_transmis[0] & ~0x07) | NIVEAU_RESEAU
    _, frame_counter, ieee, _, _ = lire_en_tete_aux(aux_transmis)
    aux_reel = bytes([sec_ctrl]) + aux_transmis[1:]
    if len(chiffre) < TAILLE_MIC:
        raise ErreurSecurite("MIC absent")
    try:
        return AESCCM(cle, tag_length=TAILLE_MIC).decrypt(
            nonce(ieee, frame_counter, sec_ctrl), chiffre, en_tete + aux_reel)
    except InvalidTag:
        raise ErreurSecurite("MIC invalide") from None


# ------------------------------------------------------------------ hachage AES-MMO

def _aes(cle, bloc):
    chiffreur = Cipher(algorithms.AES(cle), modes.ECB()).encryptor()
    return chiffreur.update(bloc) + chiffreur.finalize()


def mmo(message):
    """Hachage Matyas-Meyer-Oseas sur AES-128 (annexe B.6 de la spec), messages < 2^16 bits."""
    bits = len(message) * 8
    rembourre = message + b"\x80"
    while len(rembourre) % 16 != 14:
        rembourre += b"\x00"
    rembourre += struct.pack(">H", bits)
    h = bytes(16)
    for i in range(0, len(rembourre), 16):
        bloc = rembourre[i:i + 16]
        h = bytes(a ^ b for a, b in zip(_aes(h, bloc), bloc))
    return h


def hmac_mmo(cle, message):
    """HMAC avec AES-MMO, blocs de 16 octets (annexe B.1.4)."""
    ipad = bytes(k ^ 0x36 for k in cle)
    opad = bytes(k ^ 0x5C for k in cle)
    return mmo(opad + mmo(ipad + message))


def cle_transport(cle_lien):
    """Key-transport key : protège la clé réseau envoyée par le Trust Center."""
    return hmac_mmo(cle_lien, b"\x00")


def cle_depuis_install_code(code_hex):
    """Clé de lien dérivée d'un install code (code + CRC-16, en hexadécimal)."""
    code = bytes.fromhex(code_hex.replace(":", "").replace(" ", ""))
    if len(code) not in (8, 10, 14, 18):
        raise ValueError("install code de 6, 8, 12 ou 16 octets + CRC attendu")
    # vérification du CRC-16/X-25 (CCITT, réfléchi, init et xor 0xFFFF)
    crc = 0xFFFF
    for octet in code[:-2]:
        crc ^= octet
        for _ in range(8):
            crc = (crc >> 1) ^ 0x8408 if crc & 1 else crc >> 1
    if (crc ^ 0xFFFF) != int.from_bytes(code[-2:], "little"):
        raise ValueError("CRC de l'install code invalide")
    return mmo(code)


# ------------------------------------------------------------------ frame counters

def frame_counter_valide(dernier, recu):
    """Un frame counter doit croître strictement (dernier = None : premier contact)."""
    return dernier is None or recu > dernier


class CompteurSortant:
    """Frame counter sortant, qui ne doit jamais repasser par une valeur déjà utilisée.

    Comme sur un vrai équipement (mémoire non volatile), on n'écrit pas à chaque trame :
    on réserve une plage de MARGE valeurs et on enregistre sa fin. Après un redémarrage,
    le compteur repart de la fin de la plage réservée : quelques valeurs sont sautées,
    aucune n'est réutilisée."""

    MARGE = 1024

    def __init__(self, reserve, sauver):
        self.valeur = reserve
        self.reserve = reserve + self.MARGE
        self.sauver = sauver  # appelé quand `reserve` change : l'appelant l'enregistre

    def suivant(self):
        valeur = self.valeur
        self.valeur += 1
        if self.valeur >= self.reserve:
            self.reserve = self.valeur + self.MARGE
            self.sauver()
        return valeur
