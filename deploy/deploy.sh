#!/usr/bin/env bash
# Run on a provisioned Linux host, from any directory.
set -Eeuo pipefail
umask 022
fail() { printf '%s\n' "$*" >&2; exit 1; }
[[ $EUID == 0 ]] || fail 'Use sudo bash deploy/deploy.sh'
repo=$(cd -- "$(dirname -- "$BASH_SOURCE")/.." && pwd -P)
app=/opt/munity
data=/var/lib/munity
config=/etc/munity/munity.env
for tool in node npm python3 nginx curl systemctl useradd tar flock; do
    command -v "$tool" >/dev/null || fail "Missing $tool"
done
exec 9>/run/munity-deploy.lock
flock -n 9 || fail 'Another deployment is running'
node -e 'const [m,n]=process.versions.node.split(".").map(Number)
if (!(m===20 && n>=19 || m===22 && n>=12 || m>22)) process.exit(1)' || fail 'Require Node 20.19.x+ within 20.x or >=22.12'
python3 -c 'import sys, venv; sys.exit(sys.version_info < (3,11))' || fail 'Require Python 3.11+ with venv'
[[ ! -e "$app/current" || -L "$app/current" ]] || fail 'current must be a release symlink'
if [[ ! -e "$data/mun_os.db" ]]; then
    for base in "$repo/backend" /home/deploy/mun-os/backend; do
        if [[ -e "$base/mun_os.db" || -e "$base/auto_saves/meeting_state.json" ]]; then
            fail "Legacy data found in $base. Follow deploy/README.md before switching releases."
        fi
    done
fi
if ! id munity >/dev/null 2>&1; then
    useradd --system --user-group --home-dir "$data" --no-create-home --shell /usr/sbin/nologin munity
fi
install -d -m 0755 "$app/releases"
install -d -o munity -g munity -m 0700 "$data"
install -d -m 0700 /etc/munity /var/backups/munity
if [[ ! -e "$config" ]]; then
    (umask 077
     python3 - "$config" <<'PY'
import secrets, sys
with open(sys.argv[1], "x") as out:
    print("ENV=production", "MUNITY_DATA_DIR=/var/lib/munity",
          "SECRET_KEY=" + secrets.token_urlsafe(48),
          "DEFAULT_ADMIN_PASSWORD=" + secrets.token_urlsafe(24), sep="\n", file=out)
PY
    )
    echo "Initial credentials are in $config (root only)"
fi
chmod 0600 "$config"
grep -qx 'ENV=production' "$config" && grep -qx "MUNITY_DATA_DIR=$data" "$config" &&
    grep -Eq '^SECRET_KEY=.+$' "$config" && grep -Eq '^DEFAULT_ADMIN_PASSWORD=.+$' "$config" ||
    fail 'Check ENV, MUNITY_DATA_DIR, SECRET_KEY and DEFAULT_ADMIN_PASSWORD in the environment file'
if grep -Eq '^DATABASE_URL=' "$config"; then
    fail 'This installer uses only /var/lib/munity/mun_os.db. Migrate custom paths first.'
fi
release=$(mktemp -d "$app/releases/$(date -u +%Y%m%dT%H%M%S)-XXXXXX")
chmod 0755 "$release"
mkdir "$release/backend" "$release/frontend"
# Copy application sources only. Never copy local data, secrets or an existing virtualenv.
(cd "$repo/backend" && tar cf - -- *.py requirements.txt models routers schemas services utils) |
    tar xf - --exclude='__pycache__' -C "$release/backend"
(cd "$repo/frontend" && tar cf - -- package.json package-lock.json index.html vite.config.js src
    ) | tar xf - -C "$release/frontend"
if [[ -d "$repo/frontend/public" ]]; then cp -R "$repo/frontend/public" "$release/frontend/"; fi
python3 -m venv "$release/venv"
"$release/venv/bin/python" -m pip install -r "$release/backend/requirements.txt"
"$release/venv/bin/python" -m pip check
python3 "$repo/deploy/prepare_speech.py" --output "$release/frontend/public/assets/speech"
(cd "$release/frontend" && npm ci --ignore-scripts --no-fund --no-audit && npm run build)
test -s "$release/frontend/dist/index.html"
unit=/etc/systemd/system/munity.service
site=/etc/nginx/conf.d/munity.conf
backup=/var/backups/munity/$(basename "$release")
mkdir -m 0700 "$backup"
for file in "$config" "$site" "$unit"; do
    if [[ -f "$file" ]]; then cp -p "$file" "$backup/"; fi
done
readlink -f "$app/current" > "$backup/release" || true
echo "Rollback files: $backup"
install -m 0644 "$repo/deploy/nginx.conf" "$site"
if ! nginx -t; then
    if [[ -f "$backup/munity.conf" ]]; then cp -p "$backup/munity.conf" "$site"; else unlink "$site"; fi
    fail 'Nginx validation failed, existing service unchanged'
fi
if systemctl is-active --quiet munity; then systemctl stop munity; fi
tar -C "$data" -cf "$backup/state.tar" .
install -m 0644 "$repo/deploy/munity.service" "$unit"
ln -s "$release" "$release.next"
mv -Tf "$release.next" "$app/current"
systemctl daemon-reload
systemctl enable --now munity nginx
systemctl reload nginx
for attempt in {1..45}; do
    if systemctl is-active --quiet munity &&
        curl -fsS --max-time 3 http://127.0.0.1:8080/api/health | grep -q '"ok":true' &&
        curl -fsS --max-time 3 http://127.0.0.1:8080/ | grep -q 'id="app"'; then
        echo "Healthy: $release on 127.0.0.1:8080"
        exit 0
    fi
    sleep 1
done
fail "Health check failed. Check journalctl -u munity and restore $backup per deploy/README.md."
