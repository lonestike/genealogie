#!/bin/sh
# Installe ou met à jour le site (Docker doit être installé) :
#   ./installer.sh mon-domaine.fr    sur un serveur, avec HTTPS
#   ./installer.sh --local           sur son ordinateur, à http://localhost:8000
set -eu
cd "$(dirname "$0")"
umask 077
if [ $# -eq 1 ]; then
  secret=$(sed -n 's/^MOT_DE_PASSE_BASE=//p' .env 2>/dev/null || true)
  [ -n "$secret" ] || secret=$(od -An -N24 -tx1 /dev/urandom | tr -d ' \n')
  if [ "$1" = --local ]; then
    port=${PORT_LOCAL:-$(sed -n 's/^PORT_LOCAL=//p' .env 2>/dev/null || true)}   # garde le port déjà choisi
    printf 'DOMAINE=localhost\nCOMPOSE_FILE=compose.yaml:compose.local.yaml\nPORT_LOCAL=%s\n' "${port:-8000}" > .env
  else
    printf 'DOMAINE=%s\n' "$1" > .env
  fi
  printf 'MOT_DE_PASSE_BASE=%s\n' "$secret" >> .env
elif [ ! -f .env ]; then
  echo "Usage : ./installer.sh nom-de-domaine   ou   ./installer.sh --local" >&2
  exit 1
fi
mkdir -p sauvegardes
docker compose up -d --build --wait
port=$(sed -n 's/^PORT_LOCAL=//p' .env)
if [ -n "$port" ]; then echo "Site : http://localhost:$port"; else echo "Site : https://$(sed -n 's/^DOMAINE=//p' .env)"; fi
docker compose logs --no-log-prefix site | grep "administrateur" | tail -1 || true
