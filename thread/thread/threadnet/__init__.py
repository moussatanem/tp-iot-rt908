"""Pilote du reseau Thread simule (TP IoT RT908) — v2 CoAP.

Decoupage :

    config.py          chemins, topologie, delais, log()
    sensor.py          SensorModel + validation des mesures
    mqtt_publisher.py  publication MQTT (mesures + etat des noeuds)
    node.py            processus CLI OpenThread + thread lecteur
    coap.py            serveur /sensor, rafraichissement, GET client
    network.py         dataset, demarrage, attente des etats
    scenarios.py       demo CoAP et scenario du noeud endormi

Le point d'entree reste ../thread_driver.py.
"""
