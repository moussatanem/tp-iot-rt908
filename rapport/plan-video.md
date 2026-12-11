# Plan de la vidéo (10 minutes au maximum)

Préparation : la pile tourne depuis au moins 5 minutes (maillage Thread formé, historique
présent). Dashboard ouvert sur http://127.0.0.1:8080 (ou le port de `PORT_DASHBOARD`), un
terminal à côté, dans ce dépôt.

| Temps | Séquence | À montrer / commande |
|---|---|---|
| 0:00 | Introduction | Sujet, schéma d'architecture du rapport (section 2.1) |
| 0:45 | Démarrage en une commande | Montrer `docker compose up -d --build` (accéléré ou déjà lancé) puis `docker compose ps` : tout est `Up`, `init` et `secrets` en `Exited (0)` |
| 1:30 | Dashboard | 10 nœuds sur 3 réseaux, valeurs et âge, état, RSSI/SNR et LQI, historique d'un nœud, compteurs |
| 2:30 | Valeur hors plage | `docker compose logs -f plateforme \| grep REJET` : rejet journalisé, compteur « Rejetés » qui monte |
| 3:00 | Interrogation Thread | Bouton « Interroger » sur un nœud Thread : envoyée puis réussie en quelques secondes |
| 3:30 | Interrogation Zigbee d'un nœud endormi | Interroger `00124b0000000003` : en attente, puis réussie au réveil |
| 4:15 | Interrogation LoRaWAN (classe A) | Interroger un nœud LoRaWAN : en attente jusqu'au prochain uplink (≤ 20 s), puis réussie |
| 5:00 | Arrêt d'un nœud | `docker compose stop capteur-2` : en retard (45 s) puis perdu (90 s) ; l'interroger : expirée à 60 s ; `docker compose start capteur-2` : nouveau join, de nouveau en ligne |
| 6:45 | Deux passerelles | `docker compose logs passerelle-1 passerelle-2` : la même trame transmise deux fois ; compteur « Dédoublonnés » LoRaWAN ; une seule mesure dans l'historique |
| 7:30 | Rejeu LoRaWAN | `docker compose logs -f capteur-1 pont-lorawan \| grep -i -E "rejeu\|REJET"` : `Rejeu de la trame FCnt n` puis `UPLINK_F_CNT_RETRANSMISSION` ; compteur « Rejetés » LoRaWAN |
| 8:15 | Redémarrage du broker | `docker compose restart mosquitto` : pilotes « hors ligne » quelques secondes, puis tout reprend sans intervention |
| 9:00 | Sécurité | `.env` absent du dépôt, secrets générés au démarrage, ACL (`mosquitto/acl`), une AppKey par nœud LoRaWAN ; ce qui n'est pas protégé (rapport section 8) |
| 9:40 | Conclusion | |

Astuce : l'arrêt d'un nœud prend 90 s avant l'état « perdu » ; lancer le `stop` puis
enchaîner sur la séquence « deux passerelles » et revenir au dashboard ensuite.
