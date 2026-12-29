#!/usr/bin/env bash
set -euo pipefail
for v in 21 25 27; do
  echo "=== eclipse-temurin:${v}-jdk ==="
  docker run --rm --network=none "eclipse-temurin:${v}-jdk" java -version 2>&1 | head -n 2
done
