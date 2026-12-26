#!/bin/bash
# Build a minimal guest from trusted local Linux binaries and a Debian cloud kernel.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
out=$(realpath -m "${1:-vm-out}")
mkdir -p "$out"
if test -e "$out/vault.raw" && test -n "${SEED_VAULT:-}"; then
 echo "Choose a new VM output directory to seed a vault." >&2;exit 1
fi
root=${SYSTEM_ROOT:-}
test -f "$root/boot/vmlinuz-${KERNEL_VERSION:-$(uname -r)}" || { echo "Choose an installed Debian cloud kernel using KERNEL_VERSION" >&2; exit 1; }
kernel=${KERNEL_VERSION:-$(uname -r)}
stage=$(mktemp -d)
trap 'rm -rf -- "$stage"' EXIT
init=$stage/init
sys=$stage/system
mkdir -p "$init"/{bin,modules,dev} "$sys"/{bin,ssl/certs}
cp "$root/boot/vmlinuz-$kernel" "$out/vmlinuz"
cp "$(command -v busybox)" "$init/bin/busybox"
cp vm/init "$init/guest-init"
cp vm/stage0 "$init/init"
printf '#!/bin/sh\nexec nc 127.0.0.1 8787\n' >"$init/bin/forward"
chmod 755 "$init/init" "$init/guest-init" "$init/bin/"*
chmod 755 "$init" "$init/bin" "$init/modules" "$init/dev"
i=0
for mod in failover net_failover virtio_net virtio_blk overlay; do
 f=$(find "$root/lib/modules/$kernel" -name "$mod.ko*" -print -quit)
 if test -z "$f"; then continue;fi
 i=$((i+1))
 case "$f" in
 *.xz) xz -dc "$f";;
 *.zst) zstd -dc "$f";;
 *.ko) cat "$f";;
 *) exit 1;;
 esac >"$init/modules/$i-$mod.ko"
done
(cd "$init"; find . -print0 | cpio -o --null -H newc --owner=0:0 >"$out/initrd")
cp "${RELAY_BINARY:-target/release/relay}" "$sys/bin/relay"
for tool in docker dockerd containerd containerd-shim-runc-v2 docker-init runc; do
 cp "$(command -v "$tool")" "$sys/bin/"
done
for exe in "$sys"/bin/*; do
 while read -r lib; do
 mkdir -p "$sys$(dirname "$lib")"; cp -L "$lib" "$sys$lib"
 done < <(ldd "$exe" 2>/dev/null |awk '/=> \// {print $3} /^[[:space:]]*\// {print $1}' || :)
done
cat /usr/share/ca-certificates/mozilla/*.crt >"$sys/ssl/certs/ca-certificates.crt"
chmod -R a+rX "$sys"
mke2fs -q -t ext4 -F -d "$sys" "$stage/system.raw" 512M
mv "$stage/system.raw" "$out/system.raw"
if ! test -e "$out/vault.raw"; then
 mkdir "$stage/state"
 if test -n "${SEED_VAULT:-}"; then
  test -f "$SEED_VAULT/vault-v2" || { echo "Expected a closed encrypted Relay vault" >&2; exit 1; }
  test -z "$(find "$SEED_VAULT" ! -type f ! -type d -print -quit)" || exit 1
  cp -R "$SEED_VAULT" "$stage/state/data"
 fi
 mke2fs -q -t ext4 -F -d "$stage/state" "$stage/vault.raw" "${VAULT_SIZE:-2G}"
 mv "$stage/vault.raw" "$out/vault.raw"
fi
if ! test -e "$out/worker.tar"; then
 docker image save relay-worker:1 -o "$out/worker.tar"
fi
