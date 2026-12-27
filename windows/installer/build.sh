#!/usr/bin/env bash
# Build TheBoardSetup-<version>-<commit>.exe from ONE commit of this repository (default HEAD).
# Needs git, curl, sha256sum, unzip-capable python3 and rootless podman. NSIS runs inside a
# throwaway Debian container (--rm); nothing is installed on the host.
#   windows/installer/build.sh [commit] [outdir]
set -euo pipefail
COMMIT=$(git rev-parse --short "${1:-HEAD}")
OUT=$(realpath -m "${2:-dist}")
VERSION=0.1.0
# NSSM build used by winget (NSSM.NSSM 2.24-101-g897c7ad); SHA256 from the winget manifest.
NSSM_URL=https://nssm.cc/ci/nssm-2.24-101-g897c7ad.zip
NSSM_SHA=99f5045fffbffb745d67fe3a065a953c4a3d9c253b868892d9b685b0ee7d07b8
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
mkdir -p "$WORK/payload/src" "$WORK/payload/tools" "$OUT"
git archive "$COMMIT" | tar -x -C "$WORK/payload/src"
for i in 1 2 3 4 5 6; do   # nssm.cc often answers 503: retry, and accept only the pinned bytes
    curl -sSL -o "$WORK/nssm.zip" "$NSSM_URL" || true
    [ "$(sha256sum "$WORK/nssm.zip" | cut -c1-64)" = "$NSSM_SHA" ] && break
    [ "$i" = 6 ] && { echo "nssm download failed or wrong SHA256" >&2; exit 1; }
    sleep 5
done
python3 -I - "$WORK/nssm.zip" "$WORK/payload/tools/nssm.exe" <<'PY'
import sys, zipfile
z = zipfile.ZipFile(sys.argv[1])
open(sys.argv[2], "wb").write(z.read("nssm-2.24-101-g897c7ad/win64/nssm.exe"))
PY
cp "$WORK/payload/src/windows/installer/theboard.nsi" "$WORK/"
podman run --rm -v "$WORK:/w:Z" -w /w docker.io/library/debian:stable-slim sh -c \
  "apt-get update -qq >/dev/null && apt-get install -y -qq nsis >/dev/null && makensis -V2 -DVERSION=$VERSION -DCOMMIT=$COMMIT -DPAYLOAD=/w/payload theboard.nsi"
EXE="TheBoardSetup-$VERSION-$COMMIT.exe"
mv "$WORK/$EXE" "$OUT/$EXE"
(cd "$OUT" && sha256sum "$EXE" | tee "$EXE.sha256")
