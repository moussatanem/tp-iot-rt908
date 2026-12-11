# Architecture de la plateforme — choix et justifications

TP IoT M2 DAS URCA — supervision de capteurs sur trois réseaux simulés : LoRaWAN, Zigbee, Thread.
Ce document motive les choix d'architecture. Il sert de base au rapport.

## 1. Vue d'ensemble

```
                        ┌───────────────────────────────────────────────┐
                        │                docker compose                 │
                        │                                               │
  ┌─────────────┐  UDP  │  ┌──────────────┐   MQTT    ┌────────────┐   │
  │ simulateur  ├───────┼─►│ Gateway      ├──────────►│            │   │
  │ LoRaWAN     │ 1700  │  │ Bridge       │           │            │   │
  │ (nœuds +    │       │  └──────────────┘           │            │   │
  │  passerelle)│       │  ┌──────────────┐           │  Mosquitto │   │
  └─────────────┘       │  │ ChirpStack v4├──────────►│  (broker)  │   │
                        │  │ + PostgreSQL │           │            │   │
                        │  │ + Redis      │           └─────┬──────┘   │
                        │  └──────────────┘                 │          │
                        │  ┌──────────────┐           MQTT │          │
                        │  │ simulateur   ├──────────►      │          │
                        │  │ Zigbee       │                │          │
                        │  │ (coord+nœuds)│                │          │
                        │  └──────────────┘                ▼          │
                        │  ┌──────────────┐           ┌────────────┐   │
                        │  │ maillage     │  CoAP/    │ collecteur  │   │
                        │  │ OpenThread + ├─────────► │ + API       │   │
                        │  │ nœuds CoAP   │  IPv6     │ (interrog.) │   │
                        │  └──────────────┘           └─────┬──────┘   │
                        │  ┌──────────────┐                │          │
                        │  │    Stockage  ◄────────────────┤          │
                        │  └──────────────┘                │          │
                        │  ┌──────────────┐           HTTP/SSE         │
                        │  │  Dashboard   ◄────────────────┘          │
                        │  └──────────────┘                            │
                        └───────────────────────────────────────────────┘
```

Principes directeurs (imposés par le sujet) :

- une seule commande : `docker compose up` ;
- aucune action manuelle après démarrage (provisioning automatique via API) ;
- 100 % local, aucune dépendance réseau externe ;
- redémarrage automatique des conteneurs (`restart: unless-stopped` + intégration continue de santé) ;
- au moins 3 nœuds par réseau, mesures périodiques validées et journalisées.

## 2. Décisions d'architecture et justifications

| # | Décision | Alternatives écartées | Justification |
|---|---|---|---|
| A1 | Un conteneur par rôle fonctionnel (simulateur réseau, bridge, serveur réseau, broker, collecteur, dashboard) | Un seul gros conteneur | Le sujet exige la reprise après redémarrage d'**un** conteneur ; un découpage par rôle rend chaque scenario de robustesse démontrable isolément |
| A2 | Chaque réseau garde son protocole natif jusqu'à un point de traduction unique : ChirpStack (LoRaWAN), le coordinateur Zigbee, le pilote Thread (`thread_driver.py`) | Uniformiser en amont | Le TP vise à démontrer les échanges réels (trames chiffrées LoRaWAN, topics MQTT, CoAP), pas seulement le format de sortie |
| A3 | Un **modèle de données commun** JSON, produit uniquement par le collecteur | Chaque réseau publie son format | La conversion est factorisée ; l'identifiant de référence (voir §4) est calculé une fois |
| A4 | Mosquitto comme broker central, avec authentification et ACL par topic | EMQX, HiveMQ | Recommandé par le cours, image Docker officielle légère, ACL plus simples que Mosquitto < 2.x ; pas besoin de cluster (TP local) |
| A5 | Dashboard web mis à jour via **SSE** depuis l'API | WebSocket, MQTT-over-WebSocket | Le flux utile est essentiellement serveur → client ; l'interrogation passe par un simple `POST` HTTP ; SSE a une reconnexion native et pas d'état à gérer |
| A6 | Interrogation par un service unique exposant la même requête pour les trois réseaux | Trois APIs spécifiques | Exigence explicite du sujet ; les délais d'expiration deviennent des paramètres par réseau |
| A7 | Stockage des mesures dans **SQLite** avec volume Docker | PostgreSQL/InfluxDB | PostgreSQL n'est utilisé que par ChirpStack (conciliation) ; pour la plateforme, SQLite suffit (fichier monté en volume, horodatage local), zéro configuration |
| A8 | Thread : pile **OpenThread réelle en mode `simulation`** (CLI `ot-cli-ftd`/`ot-cli-mtd`, radio virtuelle UDP), pilotée par un driver Python ; interrogation par GET CoAP sur le ML-EID | Nœuds CoAP simulés purs (autorisé par le sujet) ; OTNS | La CLI `simulation` forme un maillage IPv6/6LoWPAN autonome, sans dispatcher ni interface web : c'est la variante retenue. OTNS et sa visualisation web sont écartés (socket Unix de dispatcher + `grpcwebproxy` pour un rendu visuel sans valeur ajoutée ici) |
| A8 bis | Thread (mise à jour du 11/12) : un 5e nœud OpenThread, **routeur de bordure**, est la passerelle ; les capteurs lui envoient leurs mesures par `POST` CoAP confirmable à travers le maillage, le pilote (son hôte) ne publie que ce qu'il a reçu ; l'interrogation part aussi du routeur de bordure | Pilote qui publie lui-même les valeurs générées | Les mesures doivent traverser le réseau comme en LoRaWAN et Zigbee ; c'est l'architecture d'un OpenThread Border Router réel |
| A9 | Zigbee : simulateur Python maison (coordinateur + nœuds) respectant le modèle d'adressage IEEE64/NWK16 et la logique clusters/attributs | Zigbee2MQTT + stacks physiques | Aucune pile Zigbee native dans Docker sans coercition matérielle ; le cours précise que seule la **radio** est simulée, le format des topics doit être réaliste |
| A10 | Provisioning par API au démarrage (script d'init, healthchecks `depends_on`) | Saisie manuelle dans l'UI ChirpStack | Exigence « aucune action manuelle », vérifiable par healthcheck intégré |

## 3. Segmentation Docker (réseaux `docker network`)

Un réseau Docker séparé par domaine limite l'exposition (`expose` plutôt que `ports` quand c'est interne) :

- `iot-lora` : simulateur_LoRaWAN, gateway-bridge, chirpstack, postgres, redis ;
- `iot-zigbee` : simulateur Zigbee + son broker MQTT interne si on le sépare ;
- `iot-thread` : maillage OpenThread + service d'interrogation Thread ;
- `iot-backbone` : broker Mosquitto principal, collecteur, stockage, API, dashboard.

Le broker Mosquitto est le **seul** point de passage entre les réseaux de capteurs et la plateforme : cohérent avec le cours (« MQTT à distribuer les messages »).

**État au terme de la partie Thread** : la tranche `mosquitto` + `thread` est réellement implémentée et tourne (`docker-compose.yml` à la racine). Les réseaux `iot-thread` et `iot-backbone` existent ; `iot-lora` et `iot-zigbee` seront créés avec leurs services respectifs. Le service `thread` est rattaché aux **deux** réseaux : il parle au broker par `iot-backbone` (nom d'hôte `mosquitto`) et n'expose aucun port vers l'hôte.

```
hôte ──8883 (TLS)──> [mosquitto] ──iot-backbone (TLS)── [thread]
                    │                          │
                    └────── iot-thread ────────┘   (maillage OpenThread interne au conteneur)
```

Détail du montage : `thread-reseau.md` §9.

## 4. Modèle de données commun

```json
{
  "network": "lorawan",
  "node_id": "0016c001ff123456",        // identifiant canonique selon le réseau (voir ci-dessous)
  "timestamp": "2026-11-20T14:42:10.512Z", // source selon le réseau (voir ci-dessous)
  "metrics": { "temperature": 21.4, "humidity": 55, "pressure": 1013, "battery": 87 },
  "link_quality": { "rssi": -97, "snr": 7.5 },  // présent si disponible
  "seq": 428                            // compteur réseau (FCnt, compteur Zigbee, Message ID CoAP)
}
```

Choix conformes au cours (p. 79) :

| Réseau | Identifiant canonique | Source de l'horodatage | Validation de la plage |
|---|---|---|---|
| LoRaWAN | DevEUI (issu de ChirpStack `application/{id}/device/{devEui}/event/up`) | Timestamp du Gateway Bridge (passe réseau) | Collecteur, après décodage |
| Zigbee | Adresse IEEE 64 bits (le NWK16 change à chaque rejointe) | Horodatage du coordinateur (le nœud peut dormir et n'a pas d'horloge fiable) | Coordinateur (rejet comptabilisé côté réseau) |
| Thread | ML-EID (adresse stable, indépendante du routage) — jamais le RLOC | Horodatage du service CoAP (réponse UDP) | Service d'interrogation |

- Rejet : une mesure hors plage ∈ {temp : [-40, 60] °C, humidité : [0, 100] %, pression : [900, 1100] hPa, batterie : [0, 100] %} est journalisée et **comptabilisée** (compteur consulté par le dashboard), jamais stockée.
- Dédoublonnage : clé `(network, node_id, seq, timestamp)`. Au niveau LoRaWAN, le Network Server déduplique déjà (scénario « reçu par deux passerelles ») ; le collecteur ajoute une garde pour les doublons MQTT (QoS 1).

## 5. Topics MQTT et QoS

### 5.1 Hiérarchie

```
tpiot/site/lorawan/up/{devEui}             mesures remontées (via collecteur après ChirpStack)
tpiot/site/lorawan/cmd/{devEui}            interrogation descendante
tpiot/site/zigbee/{ieeeAddr}              état d'un nœud (format {cluster}/{attribut})
tpiot/site/zigbee/{ieeeAddr}/get           demande de lecture d'attribut
tpiot/site/thread/up/{mlEid}               mesures Thread (modèle commun, QoS 1)
tpiot/site/node/{nodeId}/status             état du nœud, message retenu (publication explicite)
tpiot/site/thread/driver/status             LWT du pilote Thread, retenu ("offline" si le conteneur meurt)
tpiot/site/internal/rejected               journal des rejets (abonnement interne uniquement)
tpiot/site/dashboard/...                   destination du dashboard (via SSE, pas directement sur le broker)
```

Conventions du cours respectées (p. 64) : hiérarchie stable et documentée, pas de `/` initial, pas de données personnelles dans le topic (l'identifiant est technique).

### 5.2 QoS

| Flux | QoS | Justification |
|---|---|---|
| Capteurs → broker | **1** | Perte inacceptable pour la preuve de livraison ; QoS 2 quadruple les échanges sans bénéfice (les mesures sont périodiques), QoS 0 risque des trous d'historique |
| Broker → collecteur | **1** | Cohérent avec le maillon amont ; le collecteur **dédoublonne** (exigence du sujet) car la QoS 1 tolère les doublons (cours p. 65) |
| Broker → dashboard | (n/a) | Le dashboard ne s'abonne pas directement au broker : il passe par l'API/SSE, ce qui évite d'exposer le broker au navigateur (cours p. 77, « droits d'accès à limiter ») |
| Statut / LWT | **1 + message retenu** | Le dashboard affiche l'état perdu dès l'arrivée d'un nouveau client ; le LWT du pilote signale la perte du conteneur Thread |

### 5.3 Authentification et ACL (Mosquitto 2.x, cours p. 69)

- `allow_anonymous false`, `password_file` : un compte par service (le collecteur, le simulateur Zigbee, l'API, ChirpStack).
- `acl_file` : le simulateur Zigbee ne peut publier que sur `tpiot/site/zigbee/#` et souscrire à `.../get` ; le collecteur souscrit à `tpiot/site/+/up/#` et souscrit/publie les commandes ; le dashboard n'a pas de compte broker du tout.
- Tranche Thread livrée : le compte `tpiot` n'écrit que sur `tpiot/site/thread/up/#`, `tpiot/site/node/+/status`, `tpiot/site/thread/driver/status` et `tpiot/site/internal/#` ; il ne lit `tpiot/#` que pour le diagnostic local. Aucun droit d'écriture hors de ces topics.
- Pas de TLS : tout reste dans l'hôte Docker, aucun lien ne sort de la machine (à documenter dans la rubrique « non protégé »).

## 6. Interrogation d'un nœud

API unique : `POST /api/query { "network": "...", "node_id": "..." }` → réponse asynchrone avec états du sujet : `sent`, `pending`, `success`, `timeout`. Chaque requête porte un `requestId` journalisé, le dashboard suit l'état via SSE.

| Réseau | Mécanisme (cours p. 71) | Délai d'expiration choisi | Pourquoi |
|---|---|---|---|
| LoRaWAN (classe A) | Enfile un downlink via l'API ChirpStack ; délivré après le prochain uplink | 300 s | Période d'émission simulée ~1-2 min ; trop court = faux « expired » |
| Zigbee | Publication `.../get` ; lecture bloquée si le nœud dort | 60 s | Le nœud se réveille périodiquement ; l'échec doit être signalé sans laisser l'utilisateur attendre indéfiniment |
| Thread | `GET coap://[mlEid]/sensor` en CON avec retransmission | 30 s | Réponse normalement immédiate ; le délai couvre un nœud endormi (SED) |

Pour Thread l'adresse **stable** ML-EID est utilisée (exigence « adresse stable du nœud » et cours p. 79) ; jamais un RLOC qui change avec la topologie.

## 7. Détail par réseau

### 7.1 LoRaWAN (ChirpStack v4)

- Simulateur Python : génère de vraies trames MAC LoRaWAN (chiffrement AES-128-CTR avec AppSKey, MIC avec NwkSKey, compteur FCnt) et l'encapsule au format Semtech UDP Packet Forwarder (`UDP 1700`).
- Activation OTAA par le sim ; **clés AppKey dérivées par nœud** (exigence sécurité, aucune clé partagée).
- Provisionnement au lancement via l'API gRPC/REST de ChirpStack : passerelle, profil de dispositif, codec de décodage, objets.
- Duple scénario robustesse : la retransmission de la même trame (même FCnt) doit être rejetée par ChirpStack (contrôle MIC/FCnt réel).

### 7.2 Zigbee

- Coordinateur + nœuds en Python (asyncio). Chaque nœud : `ieeeAddr` 64 bits fixe, `nwkAddr` 16 bits attribué à la jointure, expositions de clusters du modèle maison (ex. `msTemp` 0x0402/attr 0x0000, `battery` 0x0001). Le modèle clusters/attributs est documenté dans le rapport.
- Coordinateur → publication MQTT des états (format `zigbee2mqtt`-like, cours p. 253).
- Sommeil simulé : cycle veille/sommeil par nœud ; pendant le sommeil, les `get` restent en `pending` jusqu'à expiration ou réveil.

### 7.3 Thread

- **Décision : pile OpenThread réelle en mode `simulation`, pilotée par la CLI** (`ot-cli-ftd` / `ot-cli-mtd`, build `script/cmake-build simulation`). Chaque nœud émet et écoute sa radio virtuelle en UDP (`port = base + NodeId`) : le maillage IPv6/6LoWPAN se forme entre processus, sans simulateur central ni dispatcher.
- Topologie : 1 Leader, 1 routeur, 2 objets terminaux (MTD). Le dataset est persistant (`dataset.txt`) et le flash de chaque nœud conservé : les ML-EID sont stables d'une relance à l'autre.
- Chaque nœud expose la ressource CoAP `/sensor` (port 5683) ; l'interrogation est un `GET coap://[<ML-EID>]/sensor` confirmable. La CLI limite le contenu d'une ressource à 15 octets (`kMaxBufferSize`) : la constante est portée à 256 dans le dépôt vendorisé (patch documenté).
- **OTNS et sa visualisation web sont écartés** : le TP est validé sur la CLI seule. OTNS exige un dispatcher à socket Unix et un `grpcwebproxy` pour un rendu visuel sans valeur ajoutée ici ; les binaires `ot-rfsim` ne sont pas utilisés.
- Publication MQTT : le pilote publie lui-même les mesures au format du modèle commun sur `tpiot/site/thread/up/<ML-EID>` (QoS 1) et l'état du nœud sur `tpiot/site/node/<ML-EID>/status` (retenu). Un LWT retenu sur `tpiot/site/thread/driver/status` signale la mort brutale du conteneur. Le pilote ne dépend pas du broker : connexion retentée en arrière-plan si Mosquitto est absent.
- **Conteneurisation faite** : le pilote est l'entrypoint du conteneur `thread` (image `tpiot-thread`, build multi-étapes depuis les sources OpenThread épinglées). Les quatre nœuds tournent *dans* le conteneur ; le maillage est donc interne et ne dépend pas du réseau Docker. Le dataset et le flash sont conservés dans le volume `thread-state`, ce qui garde les ML-EID stables d'un `up`/`down` à l'autre. Détail : `thread-reseau.md` §9.
- Sommeil (SED) : **fait**. Le nœud 4 est configuré en objet terminal endormi (`mode -`, `pollperiod 5000 ms`, sommeil profond 120 s pendant la démonstration) ; une interrogation pendant le sommeil expire côté service, mais la trame est bufferisée par le parent et délivrée au poll suivant. Chronologie : `thread-coap.md` §7.

## 8. Sécurité

Mesures prévues :

- aucun secret dans le dépôt : `.env` (git-ignoré) + `${...}` dans compose ; patrons `.env.example` documentés ;
- mots de passe/admin des services modifiés (y compris ChirpStack) via variables ;
- **une clé LoRaWAN par nœud** (AppKey, NwkSKey/AppSKey dérivées) ;
- validation systématique des plages **avant stockage et avant affichage** ;
- ACL Mosquitto par service.

Explicitement **non protégé** (à assumer dans le rapport) :

- pas de TLS entre conteneurs (local uniquement, localhost) ;
- pas de DTLS sur CoAP ni de Secure Element : les secrets résident en clair dans les conteneurs de simulation ;
- l'API d'interrogation n'a pas d'authentification d'utilisateur final ;
- WSL2 et les registres Docker ne sont pas durcis (images officielles quelconques) ;
- le serveur Zigbee simulé n'a pas de chiffrement de niveau réseau (la vraie pile aurait AES-128-CCM).

## 9. État d'avancement et prochaines étapes

| # | Étape | État |
|---|---|---|
| 1 | Environnement (Docker Desktop + intégration WSL, voir `environnement-wsl.md`) | Fait |
| 2 | Maillage Thread : pile OpenThread CLI `simulation`, 1 Leader + 1 routeur + 2 enfants, dataset persistant, ML-EID stables | **Fait** (prototype hors Docker, `~/src/thread`) |
| 3 | Ressource CoAP `/sensor` sur chaque nœud, interrogation GET sur ML-EID, expiration sur nœud arrêté | **Fait** (patch `kMaxBufferSize` de la CLI, voir `thread-coap.md`) |
| 4 | Publication MQTT des mesures Thread (modèle commun, QoS 1, topic d'état retenu) | **Fait** (vérifié de bout en bout, voir `thread-reseau.md` §8) |
| 5 | Sommeil (SED) pour le scénario « interrogation d'un nœud endormi » | **Fait** — nœud 4 en `mode -` + `pollperiod`, expiration à 29,1 s, trame bufferisée délivrée au réveil (voir `thread-coap.md` §7) |
| 6 | `docker-compose.yml` : 4 réseaux Docker, healthchecks, `restart: unless-stopped` | **Partiel** — tranche `mosquitto` + `thread` en place (réseaux `iot-thread` et `iot-backbone`, healthchecks, `restart: unless-stopped`) ; `iot-lora` et `iot-zigbee` suivront avec leurs services |
| 7 | Conteneur `thread` : le pilote devient l'entrypoint, réseau `iot-thread` | **Fait** — image `tpiot-thread` (build multi-étapes), volume `thread-state`, publication MQTT vérifiée depuis le conteneur |
| 8 | Provisioning ChirpStack (API) + passerelle + nœuds LoRaWAN simulés | À faire |
| 9 | Simulateur Zigbee (coordonnateur MQTT + LWT) | À faire |
| 10 | Collecteur (modèle commun, rejets, doublons) + stockage | À faire |
| 11 | API d'interrogation + SSE, dashboard | À faire |
| 12 | Scénarios de robustesse enregistrés pour la vidéo | À faire |
