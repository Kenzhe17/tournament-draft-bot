#!/bin/sh
# SERVICE_ROLE-aware entrypoint — mirrors Dockerfile CMD so nixpacks
# builds behave identically to the Docker image:
#   panel    → Control Center (uvicorn :$PORT)
#   combined → supervisor: Discord bot + Control Center
#   (unset)  → Discord bot only
if [ "$SERVICE_ROLE" = "panel" ]; then
    exec uvicorn control_center.main:app --host 0.0.0.0 --port "${PORT:-8080}"
elif [ "$SERVICE_ROLE" = "combined" ]; then
    exec python combined.py
else
    exec python bot.py
fi
