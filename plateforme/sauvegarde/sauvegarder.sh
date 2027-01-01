#!/bin/sh
# Une copie de la base par jour. Le nom porte le jour du mois : on garde donc 28 à 31 copies, sans rien effacer.
umask 077
while true; do
  f="/sauvegardes/genealogie-jour-$(date +%d).dump"
  if pg_dump -Fc -f "$f.partiel"; then
    mv "$f.partiel" "$f"
    echo "sauvegarde faite : $f"
    sleep 86400
  else
    echo "sauvegarde ratée, nouvel essai dans 10 minutes" >&2
    sleep 600
  fi
done
