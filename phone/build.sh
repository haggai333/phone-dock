#!/usr/bin/env bash
# Build the small on-phone helper (needs a JDK and the Android SDK).
set -euo pipefail
cd "$(dirname "$0")"
SDK="${ANDROID_HOME:-$HOME/Android/Sdk}"
JAR=$(ls -d "$SDK"/platforms/android-*/android.jar | sort -V | tail -1)
D8=$(ls -d "$SDK"/build-tools/*/d8 | sort -V | tail -1)
rm -rf ../build/phone; mkdir -p ../build/phone
javac --release 11 -nowarn -cp "$JAR" -d ../build/phone java/Tether.java
"$D8" --min-api 30 --lib "$JAR" --output ../build/phone/tether.jar ../build/phone/*.class
cp ../build/phone/tether.jar tether.jar
