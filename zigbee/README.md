# projet_908 : réseau Zigbee simulé

Un coordinateur (Trust Center) et trois nœuds, dont un endormi. La radio est simulée en UDP.
Les trames suivent les couches NWK et APS de Zigbee PRO, et la charge utile est en ZCL (zigpy).

| Fichier | Rôle |
|---|---|
| `frame.py` | trames NWK et APS, sécurité NWK, commande APS Transport-Key |
| `securite.py` | AES-128-CCM\*, en-tête auxiliaire, AES-MMO / HMAC, install codes, frame counters |
| `zdo.py` | association (ASSOC_REQ / ASSOC_RSP) |
| `zcl.py` | clusters et attributs ZCL |
| `coordinateur.py` | coordinateur et Trust Center, passerelle MQTT |
| `node.py` | nœud capteur |

## Format de trame (petit-boutiste)

```
NWK (clair, 16 o) : frame control | NWK dest | NWK source | rayon | séquence | IEEE source
aux. (14 o)       : security control | frame counter | IEEE source | n° de clé
APS (chiffré)     : frame control | endpoint dest | cluster | profil | endpoint src | compteur APS | ZCL
MIC (4 o)
```

## Sécurité

- **NWK** : AES-128-CCM\*, niveau 5 (ENC-MIC-32), avec la clé réseau. Le nonce est formé
  de l'IEEE source, du frame counter et du security control. Le MIC couvre l'en-tête NWK et
  l'en-tête auxiliaire. Le niveau est transmis à 0 et rétabli par le récepteur, comme le
  veut la spécification.
- **Trust Center** : la clé réseau est tirée au hasard au premier démarrage et conservée dans
  `/data/securite.json`. Après l'association (en clair), le coordinateur envoie un
  *Transport-Key* APS chiffré avec HMAC-MMO(clé de lien, `0x00`). La clé de lien est
  `ZigBeeAlliance09` par défaut, ou bien `MMO(install code)` si l'install code du nœud est
  déclaré (`INSTALL_CODE` côté nœud, `INSTALL_CODES=ieee:code,...` côté coordinateur).
- **Anti-rejeu** : le frame counter de chaque émetteur doit croître strictement. Le
  coordinateur garde le dernier accepté par nœud dans `nodes.json`. Les compteurs sortants
  sont enregistrés par plages de 1024 et ne sont donc jamais réutilisés après un redémarrage.
- **Rejoin** : un nœud qui a gardé la clé (`FICHIER_ETAT`) se ré-associe en trames chiffrées.
  Sinon, il repasse par le Trust Center, si `REJOIN_TC=1`.
- **Refusées et comptées** (`security_rejected`) : trame applicative en clair, MIC faux,
  frame counter rejoué.

Variables de démonstration côté nœud : `REPLAY_RATE` (rejeu d'une trame déjà émise),
`TAMPER_RATE` (octet chiffré modifié en route) et `DUP_RATE` (retransmission APS, écartée
par le dédoublonnage).

## Reprise après un redémarrage

- **TLS** : le coordinateur se connecte au broker en 8883 et vérifie son certificat avec la CA
  du projet (`MQTT_CA_FILE`) avant d'envoyer son mot de passe. Le broker de ce dépôt (compose
  autonome) crée sa CA et son certificat au premier démarrage, comme celui de la plateforme.
- **MQTT** : le coordinateur se connecte en MQTT 5 avec une session persistante (Clean
  Start à 0, `MQTT_SESSION_EXPIRY`, 1 h par défaut). Une demande d'interrogation publiée
  pendant son arrêt lui est remise à la reconnexion, sauf si sa durée de vie (Message
  Expiry Interval) est écoulée. La durée qui reste sert d'échéance à l'interrogation.
- **Interrogations** : elles sont enregistrées dans `/data/interrogations.json`, avec le
  TSN ZCL. Après un redémarrage, les lectures sont renvoyées tout de suite et l'échéance
  d'origine est conservée. Une demande remise en double (QoS 1) est ignorée grâce à son
  `request_id`.
