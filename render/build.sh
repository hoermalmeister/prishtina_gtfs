#!/usr/bin/env bash
# Build pro Render: závislosti + kód realtime serverů z ostatních repozitářů.
set -euo pipefail
cd "$(dirname "$0")"
pip install -r requirements.txt
rm -rf src && mkdir -p src
# další feedy: přidej repozitář sem a do FEEDS v hub.py
git clone --depth 1 https://github.com/hoermalmeister/zadar_gtfs.git src/zadar_gtfs
