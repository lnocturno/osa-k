#!/usr/bin/env bash
# Run inside the selected image with only the output directory mounted writable.
set -euo pipefail

python3 --version
rpm -q kernel-devel gcc clang clang-tools-extra cppcheck
if [[ $1 != upstream ]]; then
    rpm -q coccinelle
fi
if [[ $1 == upstream ]]; then
    cat /opt/upstream/.local/share/osa-k/revisions "$CHECKPATCH_PATH/checkpatch-source.txt"
    for tool in sparse smatch spatch; do
        test "$(command -v "$tool")" = "/opt/upstream/.local/share/osa-k/bin/$tool"
    done
    test "$(./osa-k locate checkpatch)" = /opt/upstream/linux/scripts/checkpatch.pl
fi

case "$1" in
    py314|py315) exec python3 .github/ci/suite.py "$1" ;;
    examples)    exec python3 .github/ci/examples.py source compiled mixed ;;
    kbuild)      rpm -q sparse smatch smatch-data
                 exec python3 .github/ci/examples.py kbuild ;;
    upstream)    exec python3 .github/ci/examples.py source kbuild ;;
    *) echo "Unknown check: $1" >&2; exit 2 ;;
esac
