# Broker de la plateforme : l'image officielle, plus openssl pour que l'entrypoint
# crée l'autorité de certification et le certificat TLS du broker au premier démarrage.
FROM eclipse-mosquitto:2
RUN apk add --no-cache openssl
