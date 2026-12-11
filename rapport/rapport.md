# Rapport du TP IoT : supervision de capteurs sur plusieurs réseaux simulés

Master 2 DAS, Université de Reims Champagne-Ardenne, RT908
Binôme : *[à compléter]*

> Version de travail. Les passages marqués `À COMPLÉTER` attendent la vidéo, l'organisation
> du binôme ou des captures. Les résultats chiffrés ont été mesurés sur la pile complète.

## 1. Introduction

L'objectif du TP est de concevoir une plateforme qui supervise des capteurs IoT répartis
sur trois réseaux : LoRaWAN, Zigbee et Thread. Aucun matériel n'est utilisé : les nœuds et
les radios sont simulés, mais les protocoles sont réels là où c'est possible (trames
LoRaWAN chiffrées et signées, commandes ZCL Zigbee, pile OpenThread et CoAP).

L'ensemble démarre avec une seule commande (`docker compose up`), sans action manuelle,
entièrement en local, sur une machine qui n'a que Docker.

## 2. Architecture

### 2.1 Vue d'ensemble

Chaque réseau garde son protocole natif jusqu'à **un point de traduction unique** (pont
LoRaWAN, coordinateur Zigbee, pilote Thread). Ce point publie les mesures au format commun
sur un broker MQTT central, qui les distribue à la plateforme (collecteur, stockage, API,
dashboard).

```
capteurs LoRaWAN ─radio UDP─> 2 passerelles ─Semtech UDP─> gateway-bridge ─> broker interne <─> ChirpStack
                                                                          (MQTT/TLS)     │
                                                                            pont LoRaWAN ─┐
nœuds Zigbee ─radio UDP (trames chiffrées)─> coordinateur (Trust Center) ─────────────────┤
4 capteurs Thread ─maillage─> routeur de bordure (nœud 5) ─> pilote Thread ───────────────┤
                                                                                          v MQTT/TLS 8883
                                       navigateur <─HTTP/SSE─ plateforme ─MQTT/TLS─> broker de la plateforme
                                                                  │
                                                               SQLite
```

| Composant | Rôle | Technologie |
|---|---|---|
| Nœuds LoRaWAN (3) | Classe A, OTAA, vraies trames LoRaWAN 1.0.3 (AES-128, MIC) | Python (`lorawan/noeud.py`, `lorawan/lorawan.py`) |
| Passerelles LoRaWAN (2) | Radio UDP côté nœuds, protocole UDP Semtech côté réseau | Python (`lorawan/passerelle.py`) |
| Gateway Bridge | Semtech UDP → MQTT | `chirpstack/chirpstack-gateway-bridge:4` |
| ChirpStack v4 | Serveur réseau : MIC, FCnt, dédoublonnage, codec, file de downlinks | + PostgreSQL + Redis + broker interne |
| Provisionnement | Passerelles, profil, codec, application, objets, clés, mot de passe admin | Python, API gRPC (`lorawan/init.py`) |
| Pont LoRaWAN | Événements ChirpStack → format commun ; interrogation → downlink | Python, paho-mqtt (`lorawan/pont.py`) |
| Nœuds et coordinateur Zigbee | Adresses IEEE/NWK, clusters ZCL, sommeil, publication MQTT | Python + zigpy (`zigbee/`) |
| Maillage Thread | 4 capteurs (Leader, routeur, 2 objets terminaux) + routeur de bordure, CoAP sur IPv6 | OpenThread CLI en mode simulation (`thread/`) |
| Broker de la plateforme | Distribution, QoS, LWT, sessions persistantes, TLS, authentification, ACL | `eclipse-mosquitto:2` + openssl (CA du projet) |
| Plateforme | Collecteur, stockage, API d'interrogation, dashboard | Python, SQLite, SSE (`plateforme/`) |

### 2.2 Justification des principaux choix

1. **Un conteneur par rôle.** Le sujet exige une reprise après redémarrage d'un conteneur :
   le découpage par rôle rend chaque scénario démontrable isolément (arrêter un nœud, une
   passerelle, un broker) et chaque composant remplaçable.
2. **Broker central unique** plutôt que des liens directs : émetteurs et récepteurs sont
   découplés (publication-abonnement), on peut ajouter un consommateur sans toucher aux réseaux.
3. **Mosquitto** : léger, authentification et ACL par topic natives. Pas de cluster
   (exécution locale) : la reprise sur panne repose sur la reconnexion des clients.
4. **Deux brokers pour LoRaWAN.** ChirpStack et le gateway-bridge dialoguent sur un broker
   interne au réseau LoRaWAN. Seul le pont est relié aux deux brokers : la plateforme ne voit
   que le format commun, et les topics internes de ChirpStack ne sont pas exposés.
5. **Réseaux Docker séparés** : les nœuds n'ont aucun accès au broker. Les nœuds LoRaWAN ne
   voient que les passerelles (`lorawan-radio`), les nœuds Zigbee que le coordinateur
   (`iot-zigbee`) ; le maillage Thread est interne à son conteneur.
6. **SSE pour le dashboard** : le flux utile va du serveur au client, le navigateur n'a pas
   besoin d'écrire sur le broker. SSE se reconnecte seul, et le navigateur n'a pas de compte MQTT.
7. **SQLite** : un fichier sur volume Docker suffit et démarre instantanément. PostgreSQL
   reste interne à ChirpStack.
8. **API d'interrogation unique** qui traduit vers le mécanisme natif de chaque réseau, avec
   un délai d'expiration par réseau (section 4).
9. **TLS partout sur MQTT**, avec une autorité de certification propre au projet créée au
   premier démarrage : pas de dépendance à une CA publique pour des noms internes
   (`mosquitto`, `mosquitto-lorawan`), et aucun port MQTT en clair (section 8).
10. **Des points de traduction qui se comportent comme de vraies passerelles** : session
   MQTT persistante, durée de vie des demandes, acquittement après enregistrement, état
   sur disque. Un redémarrage ne perd ni demande ni réponse (sections 5 et 7).

## 3. Les trois réseaux

### 3.1 LoRaWAN

**Trames réelles.** `lorawan.py` construit et vérifie les trames LoRaWAN 1.0.3 : Join
Request signé, Join Accept déchiffré et vérifié, dérivation des clés de session (NwkSKey,
AppSKey), chiffrement AES-128 de la charge utile, MIC en AES-CMAC. ChirpStack les traite
comme celles d'un vrai capteur.

**Nœuds.** Trois nœuds de classe A, activés par OTAA, chacun avec sa propre AppKey. Toutes
les 20 s, un nœud envoie ses mesures sur le FPort 1, puis ouvre sa fenêtre de réception
(3 s) : en classe A, le réseau ne peut lui parler que juste après un uplink. Le reste du
temps, sa radio est « éteinte » et les trames reçues sont jetées.

**Radio et passerelles.** La radio est simulée en UDP : chaque trame est envoyée aux deux
passerelles, qui la transmettent au gateway-bridge avec le vrai protocole UDP de Semtech
(`PUSH_DATA`, `PULL_DATA`, `PULL_RESP`, `TX_ACK`). Chaque passerelle simule sa distance :
passerelle-1 proche (RSSI ≈ -75 dBm, SNR ≈ 9 dB), passerelle-2 loin (RSSI ≈ -105 dBm,
SNR ≈ 2 dB). Chaque uplink est donc reçu deux fois, ce qui met en jeu le dédoublonnage.

**Provisionnement automatique.** Au démarrage, le service `init` (API gRPC de ChirpStack) :
remplace le mot de passe `admin/admin` par un mot de passe aléatoire, crée le profil d'objet
(EU868, LoRaWAN 1.0.3, classe A, OTAA) avec le codec, l'application, les deux passerelles et
les trois objets, et tire une AppKey par nœud. Relancé, il retrouve ce qui existe et ne crée
pas de doublons.

**Codec.** La charge utile fait 7 octets, décodés par un codec JavaScript exécuté par
ChirpStack :

| Octets | Mesure | Codage |
|---|---|---|
| 0-1 | température | °C × 100, entier signé |
| 2-3 | humidité | % × 100 |
| 4-5 | pression | hPa × 10 |
| 6 | batterie | % |

**Pont.** Il lit les uplinks décodés (`application/+/device/+/event/up`) et les publie au
format commun, avec `seq` = FCnt et la qualité de liaison de la meilleure passerelle
(RSSI, SNR). Il lit aussi les événements `log` de ChirpStack pour compter les trames
refusées (rejeu). Il publie l'état des nœuds (`offline` après 90 s sans uplink), ses
compteurs et son propre état, avec un LWT.

### 3.2 Zigbee

**Adressage.** Chaque nœud a une adresse IEEE sur 64 bits fixe (`0x00124B000000000x`) et
reçoit du coordinateur une adresse réseau (NWK) sur 16 bits, tirée parmi les adresses
libres. Un nœud redémarré retrouve la même NWK. L'identifiant de référence publié est
l'adresse IEEE, car l'adresse NWK peut changer.

**Trame.** Couches NWK et APS de Zigbee PRO, en petit-boutiste. En-tête NWK en clair
(frame control, NWK destination et source, rayon, numéro de séquence, IEEE source), puis
la trame APS (endpoints, cluster, profil, compteur APS) et sa charge utile ZCL ou ZDO
encodée avec zigpy.

**Sécurité.** Celle de Zigbee PRO, implémentée et non simulée par un indicateur :

- *Sécurité NWK* : AES-128-CCM\* au niveau 5 (chiffrement + MIC de 32 bits), avec la clé
  réseau. En-tête auxiliaire (security control, frame counter, IEEE source, numéro de clé),
  nonce de 13 octets (IEEE source, frame counter, security control) ; le MIC couvre
  l'en-tête NWK et l'en-tête auxiliaire. Comme le veut la spécification, le niveau est
  transmis à 0 et rétabli par le récepteur.
- *Trust Center* (le coordinateur) : il tire la clé réseau au premier démarrage et la
  conserve (volume `coordinateur-data`). Après l'association, qui se fait en clair comme
  l'association MAC, il envoie la clé réseau par une commande APS *Transport-Key* chiffrée
  avec la key-transport key, soit HMAC-MMO(clé de lien, `0x00`). La clé de lien est la clé
  globale `ZigBeeAlliance09`, ou celle dérivée d'un *install code* (hachage AES-MMO, CRC
  vérifié) : c'est le cas du nœud 2.
- *Anti-rejeu* : frame counter de 32 bits, strictement croissant par émetteur. Le
  coordinateur garde le dernier accepté pour chaque nœud, et les nœuds celui du coordinateur.
  Les frame counters sortants sont enregistrés par plages de 1024, comme dans la mémoire
  non volatile d'un vrai équipement : après un redémarrage, aucune valeur n'est réutilisée.
- *Rejoin* : un nœud qui a déjà la clé réseau se ré-associe par des trames chiffrées. Un nœud
  qui l'a perdue repasse par le Trust Center (politique `REJOIN_TC`).
- Une trame applicative en clair, un MIC faux ou un frame counter rejoué sont refusés,
  journalisés et comptés (`security_rejected`, inclus dans `rejected`). Le nœud 1 en injecte
  pour la démonstration (`REPLAY_RATE`, `TAMPER_RATE`). Un doublon injecté (`DUP_RATE`) est
  une retransmission APS : nouvelle trame NWK, même compteur APS, écartée par le dédoublonnage.

**Clusters et attributs (endpoint `0x01`, clusters standards de la ZCL) :**

| Cluster | Nom ZCL | Attribut | Type | Échelle | Plage valide |
|---|---|---|---|---|---|
| `0x0402` | Temperature Measurement | `0x0000` MeasuredValue | int16 | 0,01 °C | -40 à 60 °C |
| `0x0405` | Relative Humidity | `0x0000` MeasuredValue | uint16 | 0,01 % | 0 à 100 % |
| `0x0403` | Pressure Measurement | `0x0000` MeasuredValue | int16 | 1 hPa | 900 à 1100 hPa |
| `0x0001` | Power Configuration | `0x0021` BatteryPercentage | uint8 | 0,5 % | 0 à 100 % |

**Cycle de vie.** Le nœud demande son association (ZDO) toutes les 2 s jusqu'à la réponse,
puis envoie toutes les 10 s un *Report Attributes* par cluster. `FAULT_RATE` injecte 10 % de
valeurs hors plage, `DUP_RATE` 5 % de trames envoyées deux fois. Le coordinateur écarte les
doublons avec le couple (IEEE, compteur APS).

**Nœud endormi.** `node3` (`SLEEPY=1`) écoute 3 s après ses mesures puis dort 20 s : les
trames reçues pendant le sommeil sont perdues. Une interrogation est une vraie commande ZCL
*Read Attributes*, renvoyée toutes les 2 s, qui réussit pendant la fenêtre d'écoute suivante.

### 3.3 Thread

Pile **OpenThread réelle en mode `simulation`**, pilotée par un driver Python
(`thread_driver.py`) : cinq nœuds `ot-cli-ftd`/`ot-cli-mtd` partagent une radio virtuelle
UDP et forment un maillage IPv6/6LoWPAN autonome, sans simulateur central. Quatre sont des
capteurs (1 Leader, 1 routeur, 2 objets terminaux) ; le cinquième est le **routeur de
bordure**, la passerelle entre le maillage et la plateforme. Le pilote est son hôte, comme
l'hôte Linux d'un OpenThread Border Router. Le dataset est persistant et le flash de chaque
nœud conservé : les ML-EID restent identiques d'une relance à l'autre, ce qui rend l'adresse
stable exploitable par le service d'interrogation.

**Les mesures traversent le maillage.** Toutes les 4 s, chaque capteur envoie sa mesure par
un `POST coap://[<ML-EID du routeur de bordure>]/measure` **confirmable** (JSON à quatre
mesures et numéro de séquence). La trame suit le vrai chemin Thread : 6LoWPAN, routage
mesh, chiffrement MAC avec la clé réseau, et pour l'objet endormi l'ACK attend chez son
parent. Le pilote ne publie que ce que le routeur de bordure a reçu ; l'identité du capteur
vient de l'adresse IPv6 source (son ML-EID), pas du contenu. À la réception, la mesure est
validée (plages), dédoublonnée par son numéro de séquence (un POST dont l'ACK se perd est
réémis) et complétée par la **qualité de liaison** : RSSI moyen et LQ (0 à 3) du capteur,
lus dans la table des voisins de son parent (objet terminal) ou du routeur de bordure
(routeur), c'est-à-dire mesurés par le récepteur. La radio simulée d'OpenThread n'a pas de
modèle de propagation : elle donne -20 dBm et LQ 3 sur tous les liens, valeurs réelles de
la pile mais constantes.

Chaque capteur sert aussi sa dernière mesure sur la ressource `/sensor` (port 5683). Une
interrogation est un `GET coap://[<ML-EID>]/sensor` confirmable émis par le routeur de
bordure. La CLI d'OpenThread limite le contenu d'une ressource à 15 octets
(`kMaxBufferSize = 16`) : la constante est portée à 256 au build de l'image
(`thread/docs/thread-coap.md`).

Le nœud 4 est configuré en **objet terminal endormi** (`mode -`, `pollperiod 5000`) : sa
radio est coupée entre deux relevés de son parent. Une interrogation pendant son sommeil
expire, mais la trame n'est pas perdue : le parent la garde et la délivre au poll suivant.
C'est la différence avec un nœud arrêté, où la trame est jetée.

**Conteneurisation.** Les quatre nœuds sont des processus internes au conteneur `thread`.
L'image est construite en deux étages : compilation (OpenThread épinglé à un commit, patch
appliqué et vérifié au build) puis exécution (Python, paho-mqtt et les deux binaires).
OTNS et sa visualisation web ont été écartés : le TP est validé sur la CLI seule.

**Ce qui reste simulé** : la valeur des capteurs (le pilote joue le rôle du convertisseur
analogique-numérique et donne la valeur à envoyer au nœud) et la radio. Tout le transport,
du capteur à la passerelle, est fait par la pile OpenThread.

**Démarrage.** Les démonstrations (rejet, GET, nœud arrêté, objet endormi) occupent le
réseau environ 80 s ; elles ne sont jouées qu'au premier démarrage (`THREAD_DEMOS=premier`).
Un redémarrage remet le service en route dès que le maillage est reformé (environ 25 s).

**Rôles élus, pas imposés.** Le pilote considère le maillage prêt quand tous les nœuds sont
rattachés à une seule partition avec un seul Leader. Il n'exige ni que le nœud 1 soit Leader
(après une fusion de partitions, le nœud 2 l'est devenu lors d'un essai), ni que les FTD
soient déjà routeurs : un FTD se rattache d'abord comme enfant et n'est promu routeur
qu'après un délai aléatoire (jusqu'à 120 s), mais il échange déjà en CoAP. Exiger une
topologie fixe bloquait le démarrage sur un comportement normal de Thread.

## 4. Échanges et modèle de données

### 4.1 Hiérarchie de topics MQTT

```
tpiot/site/<réseau>/up/<id>          mesures au format commun                   QoS 1
tpiot/site/<réseau>/stats            compteurs du coordinateur / pilote / pont  QoS 1, retenu
tpiot/site/<réseau>/driver/status    état du point de traduction (LWT)          QoS 1, retenu
tpiot/site/node/<id>/status          état du nœud : online / offline            QoS 1, retenu
tpiot/site/<réseau>/cmd/<id>         demande d'interrogation (plateforme)       QoS 1
tpiot/site/node/<id>/query           état de l'interrogation                    QoS 1
```

`<réseau>` vaut `lorawan`, `zigbee` ou `thread`. `<id>` est l'identifiant stable du nœud
dans son réseau : DevEUI (LoRaWAN), adresse IEEE (Zigbee), ML-EID (Thread). Le réseau est
dans le topic, donc une ACL par compte limite chaque point de traduction à ses propres
topics ; le niveau `site` permet d'ajouter un autre site sans changer la hiérarchie.

### 4.2 QoS

| Flux | QoS | Motif |
|---|---|---|
| Mesures (réseaux → broker → collecteur) | 1 | « au moins une fois » : pas de perte, et les doublons sont écartés par le collecteur |
| Interrogations (demande et états) | 1 | une demande ou un état perdu laisserait l'interrogation sans réponse ; demandes avec une durée de vie (Message Expiry Interval) et sessions persistantes |
| États des nœuds, des pilotes, compteurs | 1, retenu | visibles tout de suite par un client qui se connecte ou se reconnecte |

La QoS 2 a été écartée : quatre messages par publication pour un gain nul, puisque la
détection des doublons est de toute façon exigée par le sujet.

### 4.3 Modèle commun

```json
{
  "network": "lorawan",
  "node_id": "70b3d57ed0000001",
  "timestamp": "2026-12-09T14:42:26.062Z",
  "seq": 22,
  "metrics": {"temperature": 21.19, "humidity": 47.8, "pressure": 1011.4, "battery": 98},
  "link_quality": {"rssi": -74, "snr": 7.9}
}
```

| Décision | Choix | Motif |
|---|---|---|
| Identifiant | DevEUI / IEEE 64 bits / ML-EID | stable dans chaque réseau (DevAddr, NWK et RLOC ne le sont pas) |
| Horodatage | réception par la passerelle (LoRaWAN), coordinateur (Zigbee), pilote (Thread) ; heure de réception de la plateforme conservée en plus | un nœud simulé ou endormi n'a pas d'horloge fiable |
| `seq` | FCnt (LoRaWAN), compteur APS (Zigbee), numéro de séquence du capteur (Thread) | sert au dédoublonnage |
| Qualité de liaison | RSSI et SNR de la meilleure passerelle (LoRaWAN), LQI (Zigbee), RSSI moyen et LQ 0-3 mesurés par le parent ou le voisin (Thread) | « lorsqu'elle est disponible » |

### 4.4 Validation et dédoublonnage

- **Validation par le collecteur, avant stockage et affichage** : réseau et identifiant
  identiques au topic, horodatage ISO 8601, `seq` entier, mesures connues, numériques et
  dans les plages (température -40 à 60 °C, humidité 0 à 100 %, pression 900 à 1100 hPa,
  batterie 0 à 100 %). Un message invalide est rejeté, journalisé et compté.
- **Dédoublonnage par le collecteur** : clé unique `(réseau, nœud, seq, horodatage)` dans
  SQLite ; une redélivrance QoS 1 est écartée et comptée.
- **Dédoublonnage en amont**, là où un vrai réseau le fait : par ChirpStack (copies reçues
  par les deux passerelles), par le coordinateur Zigbee (retransmissions APS) et par le
  routeur de bordure Thread (POST CoAP réémis, même numéro de séquence). Ces doublons
  n'atteignent jamais le broker. Le compteur « Dédoublonnés » de la plateforme ne compte
  donc que les redélivrances MQTT (QoS 1, après une coupure) et reste normalement à 0 : ce
  n'est pas une fonction en panne, l'infobulle du dashboard l'explique, et les compteurs de
  chaque réseau sont affichés à côté (ex. après 12 min : 63 copies écartées par ChirpStack,
  15 par le coordinateur Zigbee, 0 côté plateforme).
- Le dashboard insère toutes les valeurs comme du texte (`textContent`), jamais comme du HTML.

### 4.5 État d'un nœud

| État | Règle | Thread | Zigbee | LoRaWAN |
|---|---|---|---|---|
| en ligne | dernière mesure récente | ≤ 12 s | ≤ 30 s | ≤ 45 s |
| en retard | mesure en retard | 12 à 30 s | 30 à 60 s | 45 à 90 s |
| perdu | au-delà, ou nœud déclaré `offline` par son réseau | > 30 s | > 60 s | > 90 s |

Les seuils suivent la période d'émission : 4 s (Thread), 10 s (Zigbee, ~23 s pour le nœud
endormi), 20 s (LoRaWAN).

## 5. Interrogation d'un nœud

API unique : `POST /api/query {"network": "...", "node_id": "..."}`, puis
`GET /api/query/<request_id>`. La plateforme publie `{"request_id": ...}` sur
`tpiot/site/<réseau>/cmd/<id>` ; le point de traduction du réseau publie l'état sur
`tpiot/site/node/<id>/query`. États : `sent` (envoyée), `pending` (en attente), `success`
(réussie, avec les valeurs lues), `timeout` (expirée), `error` (demande invalide).

| Réseau | Mécanisme natif | Expiration |
|---|---|---|
| LoRaWAN classe A | downlink FPort 2 mis en file dans ChirpStack, délivré après le prochain uplink ; le nœud répond par un uplink FPort 2 | 60 s (une période de 20 s + marge) |
| Zigbee | *Read Attributes* ZCL, renvoyé toutes les 2 s | 60 s (plus de deux cycles du nœud endormi) |
| Thread | `GET coap://[ML-EID]/sensor` confirmable, émis par le routeur de bordure | 30 s |

Si le réseau ne répond plus du tout (point de traduction arrêté), la plateforme déclare
elle-même l'expiration 5 s après le délai. Le dashboard lance une interrogation et suit son
état en temps réel.

**Reprise après un redémarrage d'un point de traduction**, identique pour les trois réseaux :
session MQTT 5 persistante (le broker garde les demandes publiées pendant l'arrêt), durée de
vie de chaque demande égale au délai du réseau (le broker jette une demande périmée et
transmet sinon le temps restant, qui sert d'échéance), PUBACK envoyé seulement une fois la
demande enregistrée sur disque, reprise des interrogations enregistrées au démarrage, et
demande remise en double reconnue à son `request_id`. Le pilote Thread se connecte au broker
dès son démarrage : une demande reçue pendant la formation du maillage attend le réseau dans
la limite de son échéance.

**Résultats mesurés (LoRaWAN)** : interrogation de `70b3d57ed0000002` réussie en 8,4 s
(attente du prochain uplink, puis réponse du nœud) ; interrogation d'un nœud arrêté :
`timeout` au bout de 60 s.

## 6. Tableau de bord

Page unique servie par la plateforme, mise à jour par SSE sans rechargement. Pour chaque
nœud : réseau, identifiant, état (en ligne, en retard, perdu), dernières valeurs et leur
âge, qualité de liaison, bouton « Interroger » et état de l'interrogation. Un clic sur un
nœud affiche son historique. Les compteurs reçus / rejetés / dédoublonnés sont affichés
pour la plateforme et pour chaque réseau, avec l'état de chaque point de traduction.

`À COMPLÉTER : capture du dashboard peuplé.`

## 7. Scénarios de robustesse

| Scénario | Comportement attendu | Mécanisme | Résultat observé |
|---|---|---|---|
| Arrêt d'un nœud | perdu, puis en ligne | plus de mesure : en retard puis perdu selon les seuils ; statut `offline` publié par le point de traduction ; au retour, `online` (LoRaWAN : nouveau join OTAA, FCnt repart de 0) | `À COMPLÉTER : horodatages pendant la vidéo` |
| Redémarrage du broker de la plateforme | reprise sans intervention | `restart: unless-stopped`, reconnexion automatique des clients, réabonnement à chaque connexion, états retenus et persistance Mosquitto | les trois points de traduction et la plateforme reconnectés en ~3 s, mesures reprises sans action |
| Redémarrage du broker interne LoRaWAN | reprise sans intervention | idem | gateway-bridge reconnecté en 1 s, ChirpStack et le pont reprennent seuls |
| Message reçu par deux passerelles | une seule mesure conservée | dédoublonnage de ChirpStack (`deduplication_delay` 200 ms), puis clé unique du collecteur | chaque uplink arrive avec 2 entrées `rxInfo` et donne une seule mesure ; le pont compte les copies écartées |
| Rejeu d'une trame LoRaWAN | trame rejetée | `REJEU_RATE` (capteur-1) réémet la dernière trame octet pour octet : MIC valide, mais FCnt déjà vu (`skip_fcnt_check=false`) | ChirpStack refuse la trame (`UPLINK_F_CNT_RETRANSMISSION`), aucun uplink publié ; le pont la compte comme rejetée |
| Interrogation d'un nœud endormi (Zigbee) | attente ou expiration signalée | `sent`, puis `pending`, lecture renvoyée toutes les 2 s | `success` au réveil, `timeout` si le nœud est arrêté |
| Coordinateur Zigbee tué pendant une interrogation (nœud endormi) | interrogation reprise, pas expirée | interrogations enregistrées dans `coordinateur-data` ; PUBACK envoyé seulement après l'enregistrement (acquittement manuel), sinon le broker remet la demande | tué 0,2 s puis 2,5 s après la demande : `1 interrogation(s) en cours reprise(s)`, `success` en 11,7 s et 13,6 s |
| Demande publiée pendant l'arrêt du coordinateur | demande remise au redémarrage | session MQTT 5 persistante (Clean Start à 0) ; durée de vie de la demande = délai d'interrogation | arrêt de 8 s : demande reçue avec 51 s de durée de vie restante, `success` |
| Coordinateur arrêté plus longtemps que le délai | demande jetée, expiration signalée | Message Expiry Interval : le broker jette la demande périmée au lieu de la remettre trop tard | arrêt de 70 s : rien n'est remis au coordinateur, `timeout` par la plateforme |
| Plateforme arrêtée pendant qu'une réponse est publiée | réponse rattachée à sa demande | session persistante de la plateforme, interrogations dans SQLite | `6 interrogation(s) reprise(s)`, puis `success` reçu à la reconnexion |
| Interrogation d'un nœud endormi (Thread, SED) | expiration signalée, puis réponse au réveil | le parent garde la trame (transmission indirecte) | en sommeil profond, la transaction CoAP du routeur de bordure expire à 23,2 s (aucun ACK) ; au réveil, un GET neuf répond ; en fonctionnement normal (poll 5 s), `success` en 2,5 s |
| Interrogation d'un nœud Thread arrêté | expiration signalée, puis retour à la normale | GET CoAP (CON) vers le ML-EID | expiration à 41,0 s, aucune réponse tardive, reprise en ~2 s avec le même ML-EID |
| Pont LoRaWAN arrêté, demande publiée pendant l'arrêt | demande remise au redémarrage | session persistante, durée de vie restante | arrêt de 6 s : demande reçue à la reconnexion, downlink mis en file, réponse du nœud 6,5 s après (ce jour-là une valeur injectée hors plage, donc `error` : la réponse est validée elle aussi) |
| Pont LoRaWAN tué (`docker kill`) pendant une interrogation | interrogation reprise | interrogation et application du nœud dans `pont-lorawan-data`, PUBACK manuel | tué 2 s après la demande, relancé à 6 s : `1 interrogation(s) en cours reprise(s)`, `success` en 13,5 s |
| Pont LoRaWAN arrêté 45 s | aucun uplink perdu | session persistante sur le broker interne, ChirpStack publie en QoS 1 | FCnt continus pour les 3 nœuds ; les seuls manquants (6) sont les 6 mesures hors plage rejetées |
| Pilote Thread arrêté, demande publiée pendant l'arrêt | demande remise, puis réponse ou expiration à l'échéance | session persistante, connexion MQTT dès le démarrage, attente du réseau | relancé à 4 s : demande remise à la reconnexion (`session reprise`), maillage reformé en ~25 s, `success` à 28,7 s. Si le maillage met plus que le délai (essai précédent : ~50 s), `timeout` à l'échéance, sans réponse tardive |
| Processus du routeur de bordure Thread tué | mesures interrompues puis reprises | supervision : relance avec le même flash, donc le même ML-EID | relancé en 2 s, mesures des 4 capteurs reprises sans action |
| Coordinateur Zigbee tué pendant une interrogation, avec TLS | interrogation reprise | idem, reconnexion TLS | `success` en 17,0 s, `session reprise` |
| Valeur hors plage | rejetée, journalisée, comptée | `FAULT_RATE` (LoRaWAN, Zigbee), mesure hors plage envoyée par le capteur Thread 3 au démarrage ; rejet par le coordinateur (Zigbee), le routeur de bordure (Thread) ou le collecteur (LoRaWAN), compté | ex. `REJET lorawan/70b3d57ed0000002 : temperature = 100.0 hors plage [-40, 60]` |

## 8. Sécurité

Mesures en place :

- **Aucun secret dans les dépôts Git** (historique vérifié) : `.env` ignoré, seuls des
  `.env.example` vides sont fournis.
- **Aucun mot de passe par défaut** : chaque compte du broker de la plateforme, du broker
  interne LoRaWAN, de PostgreSQL, la clé de l'API ChirpStack et le compte admin ChirpStack
  reçoivent un secret aléatoire au premier démarrage (volumes `mqtt-secrets` et
  `lorawan-secrets`). Chaque service ne monte que le dossier de son compte, en lecture seule.
- **Clés LoRaWAN propres à chaque nœud** : une AppKey aléatoire par nœud ; chaque nœud ne
  monte que la sienne.
- **Broker** : authentification obligatoire, un compte par service, ACL par topic ; les
  nœuds et le navigateur n'ont pas de compte.
- **MQTT en TLS uniquement**, sur les deux brokers (port 8883, TLS 1.2 minimum, TLS 1.3
  négocié par tous les clients). Chaque broker a une autorité de certification créée au
  premier démarrage (clé EC P-256) ; sa clé privée ne quitte pas le volume des secrets. Elle
  signe le certificat du broker (nom DNS vérifié par les clients, validité 397 jours, refait
  automatiquement à moins de 30 jours de l'échéance). Chaque client (pilotes, pont,
  plateforme, ChirpStack, gateway-bridge) reçoit le certificat de la CA et vérifie le broker
  avant d'envoyer son mot de passe. Le port 1883 n'existe plus.
- **Zigbee** : trames chiffrées et authentifiées (AES-128-CCM\*, MIC de 32 bits), Trust
  Center, anti-rejeu par frame counter (section 3.2).
- **Thread** : maillage chiffré par la pile OpenThread (clé réseau du dataset, AES-CCM au
  niveau MAC) ; un nœud sans le dataset ne peut ni écouter ni émettre dans le maillage.
- **Validation des données avant stockage et avant affichage** (section 4.4).
- Interfaces exposées (dashboard, interface ChirpStack) seulement sur `127.0.0.1`.

Ce qui n'est pas protégé :

- Dashboard et API en HTTP, sans authentification (accès limité à la machine, 127.0.0.1).
- PostgreSQL, Redis et l'API gRPC de ChirpStack sans TLS, sur le réseau interne `lorawan-lns`.
- Authentification MQTT par mot de passe, à l'intérieur de TLS ; pas de certificat client.
  Les CA ne sont pas révocables (pas de CRL) : il faut recréer le volume des secrets.
- Le compte `plateforme` lit tous les topics.
- La radio simulée est de l'UDP : tout conteneur d'un réseau radio peut émettre ou
  écouter. Le contenu reste chiffré et signé dans les trois réseaux. CoAP n'utilise pas DTLS
  dans le maillage Thread, comme la plupart des déploiements : la couche MAC Thread chiffre
  déjà chaque trame.
- Passerelles LoRaWAN → gateway-bridge en protocole UDP Semtech, sans chiffrement de
  transport (c'est le protocole ; les trames LoRaWAN qu'il porte restent chiffrées).
- Zigbee : avec la clé de lien globale `ZigBeeAlliance09` (connue de tous), un intrus qui
  capte le *Transport-Key* d'une association obtient la clé réseau, et le rejoin par le Trust
  Center lui permet de se faire passer pour un nœud connu. Ce sont les limites réelles de
  Zigbee ; les install codes (nœud 2) et `REJOIN_TC=0` les ferment. Pas de renouvellement
  de la clé réseau (*Switch-Key*).
- LoRaWAN : JoinEUI à zéro, pas de serveur de join séparé (ChirpStack détient toutes les
  AppKey) ; LoRaWAN 1.0.3 n'a qu'une clé racine par nœud (contre deux en 1.1) ; le downlink
  d'interrogation n'est pas confirmé.
- Les secrets sont en clair dans les volumes Docker (lisibles par root sur l'hôte) et ne
  sont pas renouvelés automatiquement.
- Images Docker officielles non durcies ; brouillage radio hors périmètre.

## 9. Démarrage et exploitation

```sh
docker compose up -d --build     # une seule commande
```

Puis http://127.0.0.1:8080 (port modifiable par `PORT_DASHBOARD` dans `.env`). Le premier
build compile OpenThread (environ 4 minutes). Mesuré le 11/12 avec des volumes vierges
(`docker compose down -v` puis `up -d`) : conteneurs lancés en 8 s ; première mesure des 3
nœuds LoRaWAN et des 3 nœuds Zigbee à 9 s ; des 4 capteurs Thread à 22 s (formation du
maillage) ; démonstrations Thread terminées et conteneur `thread` sain à 99 s. Aucune action
manuelle.

| Volume | Contenu |
|---|---|
| `mqtt-secrets`, `lorawan-secrets`, `lorawan-cles` | secrets et clés générés au premier démarrage |
| `plateforme-data` | base SQLite des mesures, des compteurs et des interrogations |
| `postgres-data`, `redis-data` | état de ChirpStack (objets, sessions) |
| `thread-state` | dataset et flash Thread (ML-EID stables), interrogations en cours |
| `coordinateur-data` | Zigbee : table des nœuds (NWK stables, frame counters), clé réseau, interrogations en cours |
| `pont-lorawan-data` | LoRaWAN : interrogations en cours, application de chaque nœud |
| `mosquitto-data`, `mosquitto-lorawan-data` | messages retenus et sessions persistantes des brokers |

## 10. Organisation du binôme

`À COMPLÉTER : répartition des tâches, méthodes de travail (Git, revues), difficultés rencontrées.`

## 11. Conclusion

`À COMPLÉTER en dernier : ce qui a été appris des trois réseaux (IP jusqu'à l'objet pour Thread
contre non-IP pour LoRaWAN et Zigbee, veille et interrogation, rôle central du broker), limites
de la simulation.`

## Annexe A. Documentation détaillée

- `lorawan/README.md` : trames, charge utile, pont, scénarios LoRaWAN.
- `zigbee/README.md` : format de trame, clusters, coordinateur.
- `thread/README.md` et `thread/docs/` : architecture, réseau Thread, CoAP, environnement.

## Annexe B. Trames observées

`À COMPLÉTER : trame Semtech UDP, événement ChirpStack décodé, requête CoAP.`
