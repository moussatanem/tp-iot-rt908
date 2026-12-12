# TP IoT RT908 — réseau Thread

Réseau Thread simulé du TP de supervision IoT (LoRaWAN, Zigbee, Thread). Pas de
matériel : la vraie pile OpenThread tourne en mode `simulation`, **un conteneur
par nœud**. Ce dépôt se lance seul (avec un broker de test), ou intégré à la
plateforme, qui le recopie avec `synchroniser.sh`.

## Le réseau

| Conteneur | Nœud | Rôle Thread |
|---|---|---|
| `thread-routeur` | 5 | routeur de bordure, Leader du réseau, seul relié au broker |
| `thread-capteur-1` | 1 | capteur FTD : rattaché comme enfant, puis routeur |
| `thread-capteur-2` | 2 | capteur FTD : rattaché comme enfant, puis routeur |
| `thread-capteur-3` | 3 | capteur MTD, objet terminal |
| `thread-capteur-4` | 4 | capteur MTD, objet terminal **endormi** (SED, relève son parent toutes les 5 s) |

- **Radio** : la radio simulée d'OpenThread envoie chaque trame en multicast UDP
  (groupe 224.0.0.116) sur l'interface choisie par `-L`. Tous les nœuds sont sur
  le réseau Docker `thread-radio` (sous-réseau fixe `10.208.90.0/24`, par lequel
  chaque nœud trouve son interface). Les capteurs n'ont accès qu'à ce réseau.
- **Routeur de bordure** : `ot-cli` en version POSIX pilote un RCP simulé
  (`ot-rcp`), comme un OTBR. Il crée l'interface `wpan0` dans le Linux du
  conteneur, annonce le **préfixe OMR** `fd11:22::/64` (chaque nœud s'y donne une
  adresse par SLAAC) et route l'IPv6 entre le maillage et le réseau `iot-thread`.
- **Formation** : au premier démarrage, le routeur de bordure tire un dataset au
  hasard. Il l'écrit, avec son adresse OMR, dans le volume partagé `thread-reseau`,
  que les capteurs montent en lecture seule (notre équivalent de la mise en
  service). Les capteurs attendent que le routeur de bordure soit prêt pour
  démarrer Thread.
- **Mesures** : toutes les 4 s, chaque capteur envoie un `POST` CoAP confirmable
  vers `/measure`, à l'adresse OMR du routeur de bordure, à travers le maillage.
  La charge utile porte son ML-EID, son numéro de séquence (gardé dans son volume)
  et la qualité de sa liaison (LQ vers son parent ; LQ et RSSI moyen pour un
  routeur). Le serveur aiocoap de l'hôte du routeur de bordure valide, dédoublonne
  et publie sur MQTT ce qu'il a reçu, sous le ML-EID.
- **Interrogation** : chaque capteur sert sa dernière mesure sur `/sensor`. Le
  routeur de bordure l'interroge par un `GET` CoAP confirmable vers son adresse
  OMR (30 s au plus). Session MQTT 5 persistante, durée de vie des demandes,
  PUBACK après enregistrement, reprise après redémarrage (`interrogations.json`).
- **État** : un capteur sans mesure depuis 20 s est publié `offline`, puis `online`
  à sa mesure suivante.
- **Reprise** : chaque nœud garde sa flash simulée dans son volume, donc le même
  ML-EID et la même adresse OMR après un redémarrage. Si le processus OpenThread
  s'arrête, le programme sort en erreur et Docker relance le conteneur.

## Code

```
thread/
  routeur.py          routeur de bordure (commande par défaut de l'image)
  capteur.py          capteur (NODE_ID, OT_BINARY, SED, INJECT_INVALID_RATE)
  threadnet/          config, nœud OpenThread, réseau, CoAP, collecte, MQTT
  Dockerfile          build OpenThread (simulation + POSIX) et image commune
docker-compose.yml    broker de test + réseau Thread, pour travailler seul
docker/mosquitto/     broker de test : configuration, ACL, mot de passe
docs/                 notes détaillées
```

Le clone OpenThread n'est pas versionné : l'image le récupère au build, à un
commit épinglé. Le premier build prend environ 4 minutes.

## Lancement seul

```bash
docker compose up -d --build
docker compose ps                         # 5 conteneurs Thread healthy en ~20 s
docker compose logs thread-routeur        # formation, capteurs vus, interrogations
docker compose logs thread-capteur-3      # rattachement, ML-EID, changements de rôle
```

Sans `.env`, le broker de test tire un mot de passe au hasard (volume `mqtt-secrets`).

## Scénarios

```bash
docker compose stop thread-capteur-3      # en retard à ~13 s, offline à ~20 s
docker compose start thread-capteur-3     # de retour en ~2 s, même ML-EID
docker compose exec thread-capteur-1 pkill ot-cli-ftd   # Docker relance le conteneur
docker compose restart thread-routeur     # prêt en ~3 s, capteurs toujours joignables
```

Mesures relevées le 12/12 sur la plateforme complète.

## Topics MQTT

| Topic | QoS | Retenu | Rôle |
|---|---|---|---|
| `tpiot/site/thread/up/<ML-EID>` | 1 | non | mesures au format commun |
| `tpiot/site/thread/stats` | 1 | oui | compteurs received / rejected / duplicates |
| `tpiot/site/node/<ML-EID>/status` | 1 | oui | état du capteur (`online` / `offline`) |
| `tpiot/site/thread/driver/status` | 1 | oui | état du routeur de bordure, LWT `offline` |
| `tpiot/site/thread/cmd/<ML-EID>` | 1 | non | demande d'interrogation (reçue) |
| `tpiot/site/node/<ML-EID>/query` | 1 | non | état de l'interrogation |

## Sécurité

- Aucun secret dans le dépôt, aucun mot de passe par défaut.
- MQTT en TLS : le routeur de bordure vérifie le certificat du broker avant
  d'envoyer son mot de passe. ACL par topic.
- Maillage chiffré par Thread (clé réseau du dataset, AES-CCM au niveau MAC).
- Non protégé : pas de DTLS sur CoAP (la couche MAC chiffre déjà chaque trame) ;
  le dataset, avec la clé réseau, est remis aux capteurs par un volume partagé et
  non par la mise en service Thread ; tout conteneur branché sur `thread-radio`
  peut écouter la radio (le contenu reste chiffré).

## Documentation

- `docs/architecture.md`, `docs/thread-reseau.md`, `docs/thread-coap.md`,
  `docs/tutoriel-thread.md` : notes de conception et tutoriel. Écrites quand les
  cinq nœuds tournaient dans un seul conteneur : ce README fait foi pour
  l'architecture actuelle.
