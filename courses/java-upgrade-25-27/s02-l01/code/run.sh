#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

echo "=== LegacyHello.java ==="
docker run --rm --network=none -v "$PWD:/work:ro" -w /work eclipse-temurin:25-jdk java LegacyHello.java

echo "=== CompactHello.java ==="
docker run --rm --network=none -v "$PWD:/work:ro" -w /work eclipse-temurin:25-jdk java CompactHello.java

echo "=== CompactWithHelper.java ==="
docker run --rm --network=none -v "$PWD:/work:ro" -w /work eclipse-temurin:25-jdk java CompactWithHelper.java "JDK 25" "JDK 27"

echo "=== PitfallNoPackage.java (expected compile error) ==="
docker run --rm --network=none -v "$PWD:/work:ro" -w /work eclipse-temurin:25-jdk java PitfallNoPackage.java || true
