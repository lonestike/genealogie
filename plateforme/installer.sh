#!/bin/sh
# Installe ou met à jour le site : ./installer.sh mon-domaine.fr   (Docker doit être installé)
set -eu
cd "$(dirname "$0")"
if [ ! -f .env ]; then
  [ $# -eq 1 ] || { echo "Usage : ./installer.sh nom-de-domaine" >&2; exit 1; }
  umask 077
  printf 'DOMAINE=%s\nMOT_DE_PASSE_BASE=%s\n' "$1" "$(od -An -N24 -tx1 /dev/urandom | tr -d ' \n')" > .env
elif [ $# -eq 1 ]; then
  sed -i "s/^DOMAINE=.*/DOMAINE=$1/" .env
fi
mkdir -p sauvegardes
docker compose up -d --build --wait
echo "En ligne : https://$(sed -n 's/^DOMAINE=//p' .env)"
docker compose logs --no-log-prefix site | grep "administrateur" | tail -1 || true
