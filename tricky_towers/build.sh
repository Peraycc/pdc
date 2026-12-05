#!/bin/bash
set -e
ROOT="$(cd "$(dirname "$0")" && pwd)"
GAME_DIR="${TRICKY_GAME_DIR:-$ROOT/refs}"
R="${TRICKY_REFS:-$GAME_DIR/TrickyTowers_Data/Managed}"
BEP="${TRICKY_BEP:-$GAME_DIR/BepInEx/core}"
S="$ROOT/src"
RES="$S"
args=""
for f in "$RES"/*.png "$RES"/art/*.png; do [ -f "$f" ] && b=$(basename "$f") && args="$args -resource:$f,$b"; done
for f in "$ROOT"/res/pur03/*; do [ -f "$f" ] && b=$(basename "$f") && args="$args -resource:$f,pur03/$b"; done

mkdir -p "$ROOT/dist"
cd "$S"
mcs -target:library -nostdlib -sdk:2 -out:"${1:-$ROOT/dist/PurBridge.dll}" \
 -r:"$R/mscorlib.dll" -r:"$R/System.dll" -r:"$R/System.Core.dll" -r:"$R/UnityEngine.dll" -r:"$R/UnityEngine.UI.dll" -r:"$R/UnityEngine.Networking.dll" \
 -r:"$R/Assembly-CSharp.dll" -r:"$R/Assembly-CSharp-firstpass.dll" -r:"$BEP/BepInEx.dll" -r:"$BEP/0Harmony.dll" -r:"$R/DOTween.dll" \
 $args $(ls *.cs)
