set -eu
: "${RUNNER_TEMP:?}"
fixture_arch=$(dpkg --print-architecture)
case "$fixture_arch" in
    amd64) fixture_sha=ae3ab86d467b8b765ea1ea3e264c11a07a6f8a73e6b3df665c787d45b9b3491f ;;
    arm64) fixture_sha=aaf42d86c34a6a8885bc9cf8078ef50b9d64c043b238f64a52c59c244f286f95 ;;
    *) echo "Unsupported Btrfs fixture architecture" >&2; exit 1 ;;
esac
curl -q -fsSL --proto '=https' --retry 3 --max-time 120 "https://deb.debian.org/debian/pool/main/b/btrfs-progs/btrfs-progs_6.14-1_${fixture_arch}.deb" -o "$RUNNER_TEMP/btrfs.deb"
echo "$fixture_sha  $RUNNER_TEMP/btrfs.deb" | sha256sum -c -
dpkg-deb -x "$RUNNER_TEMP/btrfs.deb" "$RUNNER_TEMP/btrfs"
export PATH="$RUNNER_TEMP/btrfs/usr/bin:$RUNNER_TEMP/btrfs/usr/sbin:$PATH"
mkfs.btrfs --version
