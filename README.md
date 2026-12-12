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
