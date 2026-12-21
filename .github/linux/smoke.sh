#!/usr/bin/env bash
# Test the payload extracted from the actual archive. The scratch filesystem
# has only aria2c, and a static QEMU interpreter for cross builds.
set -euo pipefail
builder=$1
work=$(mktemp -d)
net=aria2-test-$$
image=
rpc=
cleanup() {
  if [[ -n $rpc ]]; then docker rm -f "$rpc" >/dev/null; fi
  if [[ -n $image ]]; then docker image rm "$image" >/dev/null; fi
  docker network disconnect "$net" "$builder" >/dev/null || true
  docker network rm "$net" >/dev/null
  rm -rf "$work"
}
docker network create --internal "$net" >/dev/null
trap cleanup EXIT
docker network connect --alias fixture.test "$net" "$builder"
mkdir "$work/root"
archive=dist/aria2-$TARGET.tar.gz
tar -xzf "$archive" -C "$work/root" ./aria2c
tar -xOf "$archive" ./build-info.json > "$work/info"
checksum=$(jq -er --arg target "$TARGET" --arg sha "$GITHUB_SHA" \
  'select(.target == $target and .commit == $sha) | .aria2c_sha256 | select(test("^[a-f0-9]{64}$"))' "$work/info")
echo "$checksum  $work/root/aria2c" | sha256sum -c -
case "$TARGET" in
  linux-amd64) emulator= ;;
  linux-arm64) emulator=aarch64 ;;
  linux-armv7) emulator=arm ;;
  linux-riscv64) emulator=riscv64 ;;
  linux-i386) emulator=i386 ;;
  *) exit 1 ;;
esac
cmd=(/aria2c)
if [[ -n $emulator ]]; then
  docker cp -L "$builder:/usr/bin/qemu-$emulator" "$work/root/qemu"
  cmd=(/qemu /aria2c)
fi
image=$(tar -C "$work/root" -cf - . | docker import -)
# Keep fixture services in the disconnected build container.
password=$(openssl rand -hex 16)
docker exec -i "$builder" bash -se -- "$password" <<'SERVER'
mkdir -p /run/sshd
useradd -m checkuser
echo "checkuser:$1" | chpasswd
ssh-keygen -A >/dev/null
/usr/sbin/sshd -o AllowUsers=checkuser -o 'ForceCommand=internal-sftp -R' -o DisableForwarding=yes
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=fixture.test \
  -addext subjectAltName=DNS:fixture.test -keyout /tmp/fixture.key -out /tmp/fixture.crt 2>/dev/null
SERVER
docker exec -d "$builder" python3 /src/.github/linux/fixture.py
for _ in {1..30}; do
  if docker exec "$builder" test -f /tmp/ready; then break; fi
  sleep 1
done
docker exec "$builder" test -f /tmp/ready
docker cp "$builder:/tmp/fixture.crt" "$work/ca.crt"
docker cp "$builder:/tmp/cookies.sqlite" "$work/cookies"
run=(--network "$net" --tmpfs /downloads -e OPENSSL_MODULES=/no-providers)
cmd+=(--no-conf --no-proxy=fixture.test --dir=/downloads --max-tries=1 --timeout=10 --connect-timeout=5)
url=https://fixture.test:8443
if docker run --rm "${run[@]}" "$image" "${cmd[@]}" "$url/check" >"$work/untrusted" 2>&1; then
  echo "Unexpected success without a trusted CA"; exit 1
fi
grep -Ei 'handshake failure|certificate verification failed' "$work/untrusted"
run+=(-v "$work/ca.crt:/etc/ssl/certs/ca-certificates.crt:ro" -v "$work/cookies:/cookies:ro")
digest=$(printf aria2-static-ok | sha256sum | cut -d' ' -f1)
download() {
  docker run --rm "${run[@]}" "$image" "${cmd[@]}" --checksum="sha-256=$digest" "$@"
}
download "$url/check"
download --async-dns=false "$url/check"
download --ftp-user=checkuser --ftp-passwd="$password" sftp://fixture.test/tmp/check
# HTTP content decoding can disable aria2's own length check. Verify output
# independently after the process exits, including Cookie authorization.
mkdir "$work/output"
docker run --rm --network "$net" -v "$work/output:/downloads" \
  -v "$work/ca.crt:/etc/ssl/certs/ca-certificates.crt:ro" -v "$work/cookies:/cookies:ro" \
  "$image" "${cmd[@]}" --load-cookies=/cookies --http-accept-gzip=true "$url/gzip"
echo "$digest  $work/output/gzip" | sha256sum -c -
rpc=$(docker run -d "${run[@]}" --network-alias rpc.test "$image" "${cmd[@]}" \
  --enable-rpc --rpc-listen-all --rpc-secret="$password" --enable-dht=false --enable-dht6=false)
docker exec -i "$builder" python3 - "$password" <<'PY'
import sys, time, xmlrpc.client
for attempt in range(20):
    try:
        with xmlrpc.client.ServerProxy("http://rpc.test:6800/rpc") as rpc:
            token = "token:" + sys.argv[1]
            if "BitTorrent" not in rpc.aria2.getVersion(token)["enabledFeatures"]:
                raise RuntimeError("BitTorrent unavailable")
            if rpc.aria2.getGlobalOption(token)["bt-remove-unselected-file-immediately"] != "false":
                raise RuntimeError("Unexpected file cleanup default")
        break
    except OSError:
        if attempt == 19:
            raise
        time.sleep(1)
PY
echo "Verified $TARGET in scratch"

# AI_ADDRCONFIG ignores loopback-only IPv6 in the isolated container.
# Exercise the identical extracted binary on the dual-stack Ubuntu runner.
if [[ $TARGET == linux-amd64 ]]; then
  export ARIA2C="$work/root/aria2c" OPENSSL_MODULES="$work/no-openssl-modules"
  python3 -B test/bt_file_selection_test.py -v
  python3 -B test/download_options_test.py
  python3 -B test/tracker_proxy_test.py
fi
