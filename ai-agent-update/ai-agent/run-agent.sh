#!/bin/sh

exec python planner.py --interactive --metrics-port "${METRICS_PORT:-9100}" $AGENT_FLAGS
