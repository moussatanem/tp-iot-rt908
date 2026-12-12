# Supervision de capteurs IoT sur trois réseaux simulés (TP RT908)

Master 2 DAS, Université de Reims Champagne-Ardenne. Trois réseaux simulés (LoRaWAN,
Zigbee, Thread) assemblés autour d'un seul broker MQTT, avec un collecteur, une API
d'interrogation commune et un tableau de bord. Seul Docker est nécessaire.

```
lorawan/       ChirpStack v4, 2 passerelles, 3 nœuds classe A, pont vers la plateforme (voir lorawan/README.md)
zigbee/        coordinateur + 3 nœuds Zigbee, dont un endormi (voir zigbee/README.md)
thread/        OpenThread en simulation, un conteneur par nœud : 4 capteurs + 1 routeur de bordure (voir thread/README.md)
mosquitto/     broker de la plateforme (TLS) : comptes, ACL, génération des mots de passe et des certificats
plateforme/    collecteur (SQLite) + API HTTP + dashboard (SSE)
```

Les dossiers `lorawan/`, `zigbee/` et `thread/` sont recopiés depuis les dépôts de travail
de chaque réseau par `synchroniser.sh` ; ce dépôt suffit à tout lancer.

## Lancement

```sh
docker compose up -d --build
```

Puis ouvrir http://127.0.0.1:8080. Si le port 8080 est déjà pris sur la machine,
le changer dans `.env` (voir `.env.example`) : `PORT_DASHBOARD=8088`.

Le premier build compile OpenThread (environ 4 minutes). Mesuré avec des volumes vierges
(`docker compose down -v` puis `up`) : conteneurs lancés en 8 s, première mesure des
3 nœuds LoRaWAN et des 3 nœuds Zigbee à 9 s. Thread, mesuré seul à partir de volumes Thread
vierges : routeur de bordure prêt à 8 s, 4 capteurs rattachés et mesurant à 11 s, les 5
conteneurs Thread sains à 17 s.

Aucune action manuelle : au premier démarrage, le broker génère un mot de passe aléatoire
par compte, une autorité de certification propre au projet et le certificat TLS du broker.
Chaque service ne monte que le dossier de son compte (mot de passe et certificat de la CA).

## Architecture

```
nœuds Zigbee ──iot-zigbee──> coordinateur ─┐
                                           │      MQTT/TLS 8883
capteurs Thread ─thread-radio─> routeur de bordure ├──iot-backbone──> mosquitto <── plateforme ──HTTP/SSE──> navigateur
 (1 conteneur par nœud, maillage IPv6)     │                                    │
nœuds LoRaWAN ─radio─> passerelles ─> ChirpStack ─> broker interne ─> pont ┘      SQLite
                                                  (MQTT/TLS 8883)
```

- Les nœuds n'ont pas accès au broker : seuls le coordinateur Zigbee, le routeur de bordure Thread et le
  pont LoRaWAN traduisent leur protocole (ZCL, CoAP, uplinks ChirpStack) en messages MQTT au format commun.
- Chaque mesure traverse réellement son réseau : trame Zigbee chiffrée jusqu'au coordinateur,
  POST CoAP des capteurs Thread à travers le maillage jusqu'au routeur de bordure (nœud 5),
  uplink LoRaWAN jusqu'à ChirpStack. Le point de traduction ne publie que ce qu'il a reçu.
- Le pont LoRaWAN est le seul service relié aux deux brokers (interne à ChirpStack et plateforme).
- Le dashboard n'a pas de compte sur le broker : il passe par l'API (HTTP + SSE).

## Topics MQTT

| Topic | Producteur | QoS | Retenu |
|---|---|---|---|
| `tpiot/site/<réseau>/up/<id>` | passerelle du réseau | 1 | non |
| `tpiot/site/<réseau>/stats` | passerelle du réseau | 1 | oui |
| `tpiot/site/<réseau>/driver/status` | passerelle du réseau (LWT) | 1 | oui |
| `tpiot/site/node/<id>/status` | passerelle du réseau | 1 | oui |
| `tpiot/site/<réseau>/cmd/<id>` | plateforme | 1 | non |
| `tpiot/site/node/<id>/query` | passerelle du réseau | 1 | non |

`<id>` : adresse IEEE 64 bits en hexadécimal pour Zigbee, ML-EID (adresse stable) pour Thread,
DevEUI pour LoRaWAN (`seq` = FCnt de la trame ; Thread : numéro de séquence du capteur ;
Zigbee : compteur APS).

`link_quality` (facultatif) : `lqi` 0-255 (Zigbee), `rssi` dBm et `snr` dB (LoRaWAN, meilleure
passerelle), `lq` 0-3 et, pour un routeur, `rssi` moyen dBm (Thread, mesurés par le capteur sur sa liaison vers le maillage).

Le broker n'écoute qu'en **TLS** (port 8883, TLS 1.2 minimum ; TLS 1.3 négocié par tous les
clients). Le certificat du broker (nom `mosquitto`) est signé par une CA créée au premier
démarrage ; sa clé privée reste dans le volume du broker. Chaque client vérifie le certificat
avec `ca.crt` avant d'envoyer son mot de passe. Aucun port MQTT en clair, même entre conteneurs.
Le broker interne LoRaWAN suit le même principe avec sa propre CA (ChirpStack, gateway-bridge, pont).

## Comptes et droits

| Compte | Écrit | Lit |
|---|---|---|
| `thread` | `thread/up`, `thread/stats`, `thread/driver/status`, `node/+/status`, `node/+/query` | `thread/cmd/#` |
| `zigbee` | `zigbee/up`, `zigbee/stats`, `zigbee/driver/status`, `node/+/status`, `node/+/query` | `zigbee/cmd/#` |
| `lorawan` | `lorawan/up`, `lorawan/stats`, `lorawan/driver/status`, `node/+/status`, `node/+/query` | `lorawan/cmd/#` |
| `plateforme` | `+/cmd/#`, `internal/#` (healthcheck) | `tpiot/#` |

## Collecteur

- Valide chaque message avant stockage : réseau et identifiant identiques au topic,
  horodatage ISO 8601, `seq` entier, mesures connues, numériques et dans les plages
  du sujet. Un message invalide est rejeté, journalisé et compté.
- Doublons : clé unique `(réseau, nœud, seq, horodatage)` dans SQLite. Une redélivrance
  QoS 1 est écartée et comptée.
- Les mesures valides sont conservées avec leur horodatage réseau et l'heure de réception
  (volume `plateforme-data`). Les compteurs sont aussi conservés.

## API

```
GET  /api/nodes                                  nœuds, dernières valeurs, seuils d'état
GET  /api/history?network=zigbee&node_id=...     historique d'un nœud
GET  /api/stats                                  compteurs plateforme et réseaux
POST /api/query  {"network": "...", "node_id": "..."}   interroger un nœud
GET  /api/query/<request_id>                     état de l'interrogation
GET  /api/events                                 flux SSE du dashboard
```

La requête d'interrogation est la même pour tous les réseaux. États : `sent` (envoyée),
`pending` (en attente), `success` (réussie), `timeout` (expirée), `error`.

| Réseau | Mécanisme | Délai d'expiration |
|---|---|---|
| Zigbee | lecture d'attribut ZCL (`Read_Attributes`) | 60 s : couvre le sommeil du nœud 3 (20 s) |
| Thread | `GET /sensor` CoAP confirmable, vers l'adresse OMR du capteur retrouvée à partir de son ML-EID | 30 s |
| LoRaWAN | downlink FPort 2 mis en file dans ChirpStack, délivré après le prochain uplink (classe A) ; le nœud répond par un uplink FPort 2 | 60 s : période de 20 s + marge |

Si le réseau ne répond plus du tout (passerelle arrêtée), la plateforme déclare l'expiration
elle-même 5 s après le délai.

Reprise après un redémarrage, de la même façon pour les trois réseaux :

- La plateforme, le coordinateur Zigbee, le routeur de bordure Thread et le pont LoRaWAN se connectent
  en MQTT 5 avec une **session persistante** (Clean Start à 0, Session Expiry Interval de 1 h).
  Le broker garde leurs abonnements et leur remet les messages QoS 1 publiés pendant leur absence.
- Chaque demande d'interrogation porte une **durée de vie** (Message Expiry Interval) égale
  au délai du réseau. Une demande restée en file plus longtemps est jetée par le broker.
  Sinon, le point de traduction reçoit la durée qui reste et s'en sert comme échéance.
- **Acquittement manuel** : le PUBACK d'une demande n'est envoyé qu'une fois la demande
  enregistrée. Une demande reçue juste avant un arrêt est remise à la reconnexion.
- Les interrogations en cours sont enregistrées : SQLite pour la plateforme, `coordinateur-data`
  (Zigbee), `thread-routeur` (Thread), `pont-lorawan-data` (LoRaWAN, avec l'application de chaque
  nœud). Après un redémarrage, elles sont reprises, et une réponse tardive est rattachée à sa
  demande. Une demande remise en double (QoS 1 = au moins une fois) est reconnue à son `request_id`.
- Le routeur de bordure Thread se connecte au broker dès son démarrage : une demande reçue pendant la
  formation du maillage attend que le réseau soit prêt, dans la limite de son échéance.
- Côté LoRaWAN, le pont a aussi une session persistante sur le broker interne (ChirpStack
  publie en QoS 1) : les uplinks reçus pendant son arrêt lui sont remis à la reconnexion.

## État d'un nœud

| État | Règle | Thread | Zigbee | LoRaWAN |
|---|---|---|---|---|
| en ligne | dernière mesure récente | ≤ 12 s | ≤ 30 s | ≤ 45 s |
| en retard | mesure en retard | 12 à 30 s | 30 à 60 s | 45 à 90 s |
| perdu | au-delà, ou nœud déclaré `offline` par son réseau | > 30 s (`offline` à 20 s) | > 60 s (`offline` à 35 s) | > 90 s |

Les capteurs Thread envoient une mesure toutes les 4 s, Zigbee toutes les 10 s (environ 23 s pour le nœud endormi), LoRaWAN toutes les 20 s.

## Vérifications

```sh
docker compose ps
docker compose logs -f plateforme

# flux MQTT complet avec le compte plateforme (TLS, certificat vérifié)
docker compose exec mosquitto sh -c 'mosquitto_sub -h localhost -p 8883 --cafile /secrets/broker/ca.crt -u plateforme -P "$(cat /secrets/plateforme/mot_de_passe)" -t "tpiot/#" -v'

# le port en clair n'existe pas
docker compose exec mosquitto mosquitto_sub -h localhost -p 1883 -t '#'    # refusé

# interroger un nœud Zigbee
curl -X POST http://127.0.0.1:8080/api/query -d '{"network":"zigbee","node_id":"00124b0000000003"}'
```

## Non protégé

- Dashboard et API en HTTP, sans authentification ; ils n'écoutent que sur 127.0.0.1.
- PostgreSQL, Redis et l'API de ChirpStack sans TLS (réseau interne `lorawan-lns`).
- Authentification MQTT par mot de passe (dans TLS), pas par certificat client.
- Le compte `plateforme` lit tous les topics.
- CoAP sans DTLS dans le maillage Thread : la couche MAC de Thread chiffre déjà chaque trame
  avec la clé réseau (AES-CCM), comme dans un vrai réseau Thread.
- Voir la section 8 du rapport pour la liste complète.
