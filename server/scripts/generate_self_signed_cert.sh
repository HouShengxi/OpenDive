#!/usr/bin/env bash
# Generate a local self-signed TLS certificate for OpenDive HTTPS/WSS gateway
set -euo pipefail

CERT_DIR="${1:-./certs}"
mkdir -p "${CERT_DIR}"

openssl req -x509 -newkey rsa:2048 -nodes \
  -keyout "${CERT_DIR}/server.key" \
  -out "${CERT_DIR}/server.crt" \
  -days 3650 \
  -subj "/CN=opendive-gateway"

chmod 600 "${CERT_DIR}/server.key"
echo "[OpenDive] Generated self-signed certificate in ${CERT_DIR}/"
