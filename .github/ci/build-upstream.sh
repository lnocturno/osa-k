#!/usr/bin/env bash
# Build the scheduled job's native tools as the unprivileged image user.
set -euo pipefail
umask 022
cd /opt/upstream
mkdir bin

checkout() {
    local name=$1 repository=$2 revision
    shift 2
    git clone --single-branch --branch master "$@" "https://github.com/$repository.git" "$name"
    revision=$(git -C "$name" rev-parse HEAD)
    printf '%s %s\n' "$name" "$revision" >> revisions
}

# Both makefiles use git describe. Keep their history and Smatch's data tree.
checkout sparse bvanassche/sparse
checkout smatch error27/smatch
for tool in sparse smatch; do
    CFLAGS="-O2 -g -std=gnu99" make -C "$tool" -j4 "$tool"
    ln -s "../$tool/$tool" "bin/$tool"
    "bin/$tool" --version
done
test -f smatch/smatch_data/kernel.unreachable.turn_off

checkout spatch coccinelle/coccinelle --depth=1
cd spatch
./autogen
./configure --prefix=/opt/upstream --enable-ocaml --enable-python \
    --with-python=/usr/bin/python3 --without-bash-completion
make -j4
make install
/opt/upstream/bin/spatch --version
