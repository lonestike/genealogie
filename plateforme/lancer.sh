#!/bin/sh
# Lance le site. Les variables viennent de compose.yaml ou de l'environnement.
exec uvicorn --factory app.main:creer_app --host "${HOTE:-0.0.0.0}" --port "${PORT:-8000}" --no-server-header --no-access-log
