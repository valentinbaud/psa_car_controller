#!/bin/bash
echo "Containerised psa_car_controller loading..."
if [ -f /data/options.json ]; then
  PSACC_OPTIONS=$(python3 -c 'import json; print(json.load(open("/data/options.json")).get("PSACC_OPTIONS", "-r --web-conf -c"))')
fi
cd "$PSACC_CONFIG_DIR"
ARGS="-p $PSACC_PORT -l 0.0.0.0 -b $PSACC_BASE_PATH $PSACC_OPTIONS"
exec psa-car-controller $ARGS
