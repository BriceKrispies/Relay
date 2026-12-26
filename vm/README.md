# Disposable QEMU deployment

Use this deployment to keep Relay, its Docker daemon and the coding CLIs inside a dedicated guest. The web interface is still available through the host's Tailscale Serve address. The guest has no host directory mount, host Docker socket, SSH service or published LAN port.

## Prepare on x86-64 Linux

Use a private account. Keep the host and hypervisor updated, encrypt storage and swap, and protect the build directory. You need roughly 6 GiB guest RAM plus host overhead and space for the Docker worker, the guest files and backups. Hardware virtualization with KVM is preferable. Without access to /dev/kvm the launcher uses QEMU software emulation, which can take several minutes to load Docker and start each CLI.

The tested build uses Debian 13, a Debian amd64 cloud kernel with matching modules, QEMU 10, Python 3 and the static Docker Engine 29 tool bundle. You need these commands on PATH:

- qemu-system-x86_64 with user-mode networking, busybox from busybox-static, cpio, mke2fs, xz, ldd, bash and python3
- docker, dockerd, containerd, containerd-shim-runc-v2, runc and docker-init from a compatible static Linux Docker distribution
- zstd if your kernel modules are zstd-compressed

On Debian the VM utilities are available in qemu-system-x86, busybox-static, cpio, e2fsprogs, xz-utils, ca-certificates and linux-image-cloud-amd64. Use trusted Docker binaries. Set KERNEL_VERSION to the exact suffix of the readable /boot/vmlinuz-* cloud kernel on your machine. The builder copies its virtio disk, virtio network, failover and overlay modules from /lib/modules. A host distribution kernel with other modular dependencies may need additional modules. Build from Linux, including when preparing a bundle for a Windows machine. Native Windows guest launching is unverified.

## Build

From the extracted relay directory, first build the worker image as described in the main README. Use the included Linux release or run the following command without test features.

```sh
cargo build --release --locked
export KERNEL_VERSION='<installed Debian cloud kernel version>'
bash vm/build.sh "$HOME/relay-vm"
```

If the Linux executable came from an archive that dropped execute bits, run `chmod +x target/release/relay` first. Use the Linux binary for building the guest. The Windows binary is for native host deployment.

The builder creates these local files:

| File | Lifetime |
| --- | --- |
| vmlinuz and initrd | Trusted boot files for the guest |
| system.raw | Read-only filesystem with Relay, Docker, runtime libraries and CA certificates |
| worker.tar | Read-only Docker image archive produced from the local relay-worker:1 tag |
| vault.raw | Private persistent ext4 disk. Relay encrypts vault contents. Filenames, sizes and filesystem metadata can still be visible. |

The VM root, scratch space and Docker state are in RAM and discarded on shutdown. Only vault.raw receives persistent guest writes. Before reading configuration, the guest verifies that the system and worker disks are read-only and the vault disk is writable. Look for RELAY_DISKS_VERIFIED at boot. The default disk size is 2 GiB. Set VAULT_SIZE before first build for a larger vault. Monitor capacity and leave headroom for atomic replacements. The guest is small, so start one turn at a time.

To migrate a closed encrypted vault, run the builder against a **new** output directory with SEED_VAULT set to the absolute path of that vault's directory. Use the same passphrase, origin and enrollment policy. The builder copies the vault. Existing source files are untouched. For legacy or native CLI transcripts, first import offline into a local encrypted vault with the host executable. Keep VM and host writes separate. To extract a stopped guest vault, use a trusted Linux machine and an offline copy of vault.raw. For example, in an empty, private recovery directory run `debugfs -R 'rdump /data .' /absolute/path/to/vault.raw`, set owner-only permissions on the extracted data directory and verify the copy with the local Relay CLI before seeding a new VM.

## Start and stop

Choose your authentication and HTTPS origin as described in the main README. Provide the selected provider credentials to the Python launcher using a local secret manager. The launcher passes configuration through a private QEMU stdin pipe after the guest turns off serial echo. QEMU process arguments and the worker image contain no API keys. The host launcher and the guest Relay process are trusted with those credentials. Protect both environments. Never run an untrusted VM bundle with real secrets.

```sh
export RELAY_ORIGIN=https://workstation.example-tailnet.ts.net
export RELAY_AUTH=hardware
export RELAY_ATTESTATION_CA="$HOME/relay-key-root.pem"
export RELAY_AAGUID='<manufacturer AAGUID>'
python3 vm/run.py "$HOME/relay-vm"
```

Enter and confirm the vault passphrase. For a disposable browser trial use RELAY_AUTH=passkey with a separate test vault and omit RELAY_ORIGIN to use http://localhost:8787. The VM owns the host's 127.0.0.1:8787 port, so stop other Relay processes first. The guest's fixed data path is /state/data. Host RELAY_DATA and RELAY_IMAGE settings do not redirect guest storage or change its worker.

The first enrollment code expires after five minutes. Register while Docker loads. Wait for RELAY_IMAGE_READY before sending a prompt. The Docker engine has no default network bridge. It loads the image locally, and each agent gets only loopback. QEMU user networking provides the guest's trusted Rust gateway with normal outbound DNS and HTTPS. The guest itself is not a network firewall. Restrict other host services with normal host and network policies.

Use Ctrl+C in the launcher after active turns finish. Wait for shutdown and back up vault.raw separately from the passphrase. Rebooting discards the guest and all open browser sessions. It preserves enrolled credentials, transcripts and successful workspace snapshots in the encrypted vault. Rebuild in a new directory to update trusted boot artifacts and the worker image. The builder preserves an existing vault.raw and worker.tar. Never start two guests against the same data disk or change the VM files while it is running.

## Verification

See ../VERIFICATION.md for the VM test and its boundaries. The VM builder uses local OS and CLI components. The distribution archives include the deployment scripts and application code. They do not redistribute the third-party VM or Docker images.
