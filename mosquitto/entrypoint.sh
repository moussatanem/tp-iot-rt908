#!/bin/sh
# Crée les comptes MQTT et le certificat TLS du broker, puis lance Mosquitto.
#
# Pas de mot de passe dans le dépôt ni de mot de passe par défaut :
#   1. s'il est donné dans .env (ignoré par git), on le prend ;
#   2. sinon on reprend celui d'un démarrage précédent (volume mqtt-secrets) ;
#   3. sinon on en tire un au hasard.
# Chaque mot de passe est écrit dans /secrets/<compte>/mot_de_passe : chaque
# service monte seulement le dossier de son compte, en lecture seule.
#
# TLS : une autorité de certification (CA) propre au projet est créée au premier
# démarrage. Sa clé privée reste dans /secrets/ca (jamais montée ailleurs). Elle signe
# le certificat du broker (nom « mosquitto », celui que les clients vérifient), refait
# s'il manque, s'il expire dans moins de 30 jours ou si la CA a changé. Chaque compte
# reçoit le certificat de la CA (/secrets/<compte>/ca.crt) pour vérifier le broker.

set -eu

umask 077
mkdir -p /secrets/ca /secrets/broker /mosquitto/data
: > /mosquitto/data/passwd

# ------------------------------------------------------------------ PKI
CA=/secrets/ca
BROKER=/secrets/broker
if [ ! -s $CA/ca.key ] || [ ! -s $CA/ca.crt ]; then
    openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes \
        -keyout $CA/ca.key -out $CA/ca.crt -days 3650 -subj "/O=TP RT908/CN=CA MQTT plateforme" \
        -addext "basicConstraints=critical,CA:TRUE" \
        -addext "keyUsage=critical,keyCertSign,cRLSign" 2>/dev/null
    echo "entrypoint : autorité de certification créée"
fi
if [ ! -s $BROKER/server.crt ] \
    || ! openssl x509 -checkend 2592000 -noout -in $BROKER/server.crt >/dev/null \
    || ! openssl verify -CAfile $CA/ca.crt $BROKER/server.crt >/dev/null 2>&1; then
    cat > $BROKER/ext.cnf <<EXT
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature
extendedKeyUsage=serverAuth
subjectAltName=DNS:mosquitto,DNS:localhost,IP:127.0.0.1
EXT
    openssl req -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes \
        -keyout $BROKER/server.key -out $BROKER/server.csr -subj "/O=TP RT908/CN=mosquitto" 2>/dev/null
    openssl x509 -req -in $BROKER/server.csr -CA $CA/ca.crt -CAkey $CA/ca.key \
        -set_serial "0x$(openssl rand -hex 16)" -days 397 -extfile $BROKER/ext.cnf \
        -out $BROKER/server.crt 2>/dev/null
    rm -f $BROKER/server.csr $BROKER/ext.cnf
    echo "entrypoint : certificat du broker émis ($(openssl x509 -noout -enddate -in $BROKER/server.crt))"
fi
cp $CA/ca.crt $BROKER/ca.crt

# ------------------------------------------------------------------ comptes
creer_compte() {
    compte=$1
    impose=$2
    mkdir -p /secrets/$compte
    fichier=/secrets/$compte/mot_de_passe
    if [ -n "$impose" ]; then
        printf '%s' "$impose" > "$fichier"
        echo "entrypoint : mot de passe de $compte fourni par .env"
    elif [ -s "$fichier" ]; then
        echo "entrypoint : mot de passe de $compte repris du volume"
    else
        tr -dc 'A-Za-z0-9' < /dev/urandom | head -c 32 > "$fichier"
        echo "entrypoint : mot de passe aléatoire généré pour $compte"
    fi
    mosquitto_passwd -b /mosquitto/data/passwd "$compte" "$(cat "$fichier")"
    # certificat public de la CA : le client vérifie qu'il parle bien au broker
    cp $CA/ca.crt /secrets/$compte/ca.crt
    chmod 644 /secrets/$compte/ca.crt
}

creer_compte thread "${MQTT_PASS_THREAD:-}"
creer_compte zigbee "${MQTT_PASS_ZIGBEE:-}"
creer_compte lorawan "${MQTT_PASS_LORAWAN:-}"
creer_compte plateforme "${MQTT_PASS_PLATEFORME:-}"

# Mosquitto lit ces fichiers après avoir quitté root
chown -R mosquitto:mosquitto /mosquitto/data $BROKER

exec mosquitto -c /mosquitto/config/mosquitto.conf
