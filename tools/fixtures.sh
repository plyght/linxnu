set -eu
: "${RUNNER_TEMP:?}"
curl -q -fsSL --proto '=https' --retry 3 --max-time 120 https://deb.debian.org/debian/pool/main/b/btrfs-progs/btrfs-progs_6.14-1_amd64.deb -o "$RUNNER_TEMP/btrfs.deb"
echo "ae3ab86d467b8b765ea1ea3e264c11a07a6f8a73e6b3df665c787d45b9b3491f  $RUNNER_TEMP/btrfs.deb" | sha256sum -c -
dpkg-deb -x "$RUNNER_TEMP/btrfs.deb" "$RUNNER_TEMP/btrfs"
export PATH="$RUNNER_TEMP/btrfs/usr/bin:$RUNNER_TEMP/btrfs/usr/sbin:$PATH"
