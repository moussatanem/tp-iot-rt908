"""Reseau Thread simule (TP IoT RT908) : un conteneur par noeud.

Points d'entree : ../routeur.py (routeur de bordure) et ../capteur.py (capteur).

    config.py          environnement, chemins, delais, adresse radio, log()
    node.py            processus CLI OpenThread + thread lecteur
    network.py         dataset, rattachement, adresses ML-EID et OMR, prefixe OMR
    sensor.py          modele de capteur + validation des mesures
    hote.py            CoAP de l'hote du routeur de bordure (aiocoap)
    collecte.py        reception des mesures, liste et etat des capteurs
    coap.py            lecture d'une reponse GET /sensor
    interrogation.py   interrogation a la demande (GET CoAP)
    mqtt_publisher.py  publication MQTT au format commun
"""
