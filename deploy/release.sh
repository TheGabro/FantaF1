#!/usr/bin/env bash
# Releases one environment on the VM. Run over ssh by .github/workflows/deploy.yml:
#   ssh <vm> bash -s -- <dir under ~> <branch> <web port> < deploy/release.sh
# Stops at the first failure and never rolls back: the previous SHA is printed for a manual one.
set -euo pipefail

dir=$1 branch=$2 port=$3
cd ~/"$dir"

current=$(git rev-parse --abbrev-ref HEAD)
if [ "$current" != "$branch" ]; then
  echo "::error::~/$dir is on '$current', expected '$branch'"
  exit 1
fi
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  echo "::error::Local changes in ~/$dir, nothing was released"
  git status --short --untracked-files=no
  exit 1
fi

before=$(git rev-parse --short HEAD)
git fetch --quiet --tags origin
echo "Before: $before"
echo "Incoming commits:"
git log --oneline "HEAD..origin/$branch"
git merge --ff-only --quiet "origin/$branch"
echo "After: $(git rev-parse --short HEAD)"
echo "New migrations:"
git diff --stat "$before" HEAD -- fantaApp/migrations

echo "::group::Site build"
docker compose up -d --build
echo "::endgroup::"
# Migrations run at container start, so the site can take a while to answer.
# Any 2xx-4xx counts: on 127.0.0.1 Django answers 400 (host not in ALLOWED_HOSTS), which still proves
# the app booted; 5xx or no answer means it did not.
code=000
for _ in $(seq 36); do
  code=$(curl -sS -o /dev/null -w '%{http_code}' "http://127.0.0.1:$port/" 2>/dev/null || true)
  case $code in [234]??) break ;; esac
  sleep 5
done
case $code in
  [234]??) echo "Site: HTTP $code" ;;
  *)
    echo "::error::Site not answering on port $port (HTTP $code). Previous SHA: $before"
    docker compose ps -a
    docker compose logs --tail=80 web
    exit 1
    ;;
esac

cd airflow
echo "::group::Airflow build"
docker compose up -d --build
echo "::endgroup::"
sleep 30
status=$(docker compose ps -a --format '{{.Service}} {{.State}} {{.ExitCode}}')
echo "$status"
# airflow-init is one-shot (must have exited 0); every other service must be running.
bad=$(echo "$status" | awk '$1 == "airflow-init" { if ($3 != 0) print $1; next } $2 != "running" { print $1 }')
if [ -n "$bad" ]; then
  echo "::error::Airflow services not running: $bad. Previous SHA: $before"
  # shellcheck disable=SC2086
  docker compose logs --tail=80 $bad
  exit 1
fi
echo "Airflow: all services running"
