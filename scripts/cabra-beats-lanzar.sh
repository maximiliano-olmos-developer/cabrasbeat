#!/bin/bash
# La Suite abre este archivo con «bash»: toda la lógica está en cabra-beats-lanzar.py (Python). Aquí solo se busca un Python y se le pasa el relevo.
AQUI="$(cd "$(dirname "$0")" && pwd)"
for c in "$HOME/IslandCrewAI/ACE-Step-1.5/.venv/bin/python3" /Library/Frameworks/Python.framework/Versions/Current/bin/python3 /usr/local/bin/python3 /opt/homebrew/bin/python3 /usr/bin/python3; do
  [ -x "$c" ] && exec "$c" "$AQUI/cabra-beats-lanzar.py" "$@"
done
