#!/usr/bin/env bash
# Commit a new results file to the `results` branch, which the Android app reads at
# https://raw.githubusercontent.com/<owner>/<repo>/results/latest.json
#
# The branch keeps latest.json plus one dated copy per day (the newest 60) and an
# index.json listing them, so the app can show history without any server.
set -euo pipefail

src="$(realpath "$1")"
keep=60
work="$(mktemp -d)"
trap 'git worktree remove --force "$work" 2>/dev/null || rm -rf "$work"' EXIT

bot=(-c "user.name=github-actions[bot]" -c "user.email=41898282+github-actions[bot]@users.noreply.github.com" -c commit.gpgsign=false)

# Work in a worktree of this checkout so the push reuses the checkout's credentials.
if git ls-remote --exit-code --heads origin results >/dev/null 2>&1; then
  git fetch --quiet --depth 1 origin +refs/heads/results:refs/remotes/origin/results
  git worktree add --quiet --detach "$work" origin/results
else
  git worktree add --quiet --detach "$work"
  git -C "$work" checkout --quiet --orphan results-new
  git -C "$work" rm -rf --quiet --ignore-unmatch .
  printf '# Results for the trader-1 app\n\nWritten by the Real-data backtest workflow. Do not edit by hand.\n' \
    > "$work/README.md"
fi

day="$(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['generated_at'][:10])" "$src")"
mkdir -p "$work/history"
cp "$src" "$work/latest.json"
cp "$src" "$work/history/$day.json"

# Keep the newest $keep dated files.
ls -1 "$work/history" | sort -r | tail -n +$((keep + 1)) | while read -r old; do
  rm -f "$work/history/$old"
done

python3 - "$work" <<'PY'
import json, sys
from pathlib import Path

root = Path(sys.argv[1])
items = []
for path in sorted((root / "history").glob("*.json"), reverse=True):
    data = json.loads(path.read_text())
    items.append({
        "date": path.stem,
        "generated_at": data.get("generated_at"),
        "gate_ok": (data.get("selfcheck") or {}).get("ok"),
        "path": f"history/{path.name}",
    })
(root / "index.json").write_text(json.dumps({"schema": 1, "history": items}, indent=1) + "\n")
PY

cd "$work"
git add -A
if git diff --cached --quiet; then
  echo "Nothing new to publish."
  exit 0
fi
git "${bot[@]}" commit --quiet -m "Results for $day"
git push --quiet origin HEAD:results
echo "Published results for $day."
