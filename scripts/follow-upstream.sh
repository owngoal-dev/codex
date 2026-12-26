#!/usr/bin/env bash
#
# Pin this packaging repo to the newest stable openai/codex rust-vX.Y.Z
# release, validate that patches/ still apply, and print what changed.
#
# Does not build debs or create a GitHub release. The scheduled workflow
# commits the pin and tags vX.Y.Z; release.yml turns that tag into packages.
# owngoal-packages picks up the newest non-preview release on its next run.
#
#   scripts/follow-upstream.sh           # rewrite configuration/ if newer
#   scripts/follow-upstream.sh --check   # exit 0 if already current
#   scripts/follow-upstream.sh --dry-run # print the candidate, change nothing
#   scripts/follow-upstream.sh --print   # one line: version sha tag

set -Eeuo pipefail

mode=apply
case "${1:-}" in
"" ) ;;
--check) mode=check ;;
--dry-run) mode=dry-run ;;
--print) mode=print ;;
-h | --help)
    sed -n '2,16p' "$0" | sed 's/^# \{0,1\}//'
    exit 0
    ;;
*)
    echo "usage: $0 [--check|--dry-run|--print]" >&2
    exit 64
    ;;
esac

repository_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
# shellcheck source=../configuration/upstream.env
source "$repository_root/configuration/upstream.env"

: "${UPSTREAM_REPO:?}"
: "${UPSTREAM_REF:?}"
: "${RUSTY_V8_REPO:?}"
: "${RUSTY_V8_REF:?}"

command -v gh >/dev/null || { echo "error: gh is not installed" >&2; exit 69; }
command -v python3 >/dev/null || { echo "error: python3 is not installed" >&2; exit 69; }

current_version="$(tr -d '[:space:]' <"$repository_root/configuration/version.txt")"
current_upstream_version="${current_version%%-*}"

read -r upstream_version upstream_tag <<EOF
$(python3 - <<'PY'
import json, re, subprocess, sys
payload = subprocess.check_output(
    ["gh", "api", "repos/openai/codex/releases?per_page=40"],
    text=True,
)
pat = re.compile(r"^rust-v(\d+\.\d+\.\d+)$")
for release in json.loads(payload):
    if release.get("draft") or release.get("prerelease"):
        continue
    match = pat.match(release.get("tag_name") or "")
    if match:
        print(match.group(1), match.group(0))
        sys.exit(0)
sys.exit("error: no stable rust-vX.Y.Z release on openai/codex")
PY
)
EOF

[[ "$upstream_version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || {
    echo "error: could not parse a stable rust-vX.Y.Z tag from openai/codex" >&2
    exit 65
}

ref_json="$(gh api "repos/openai/codex/git/ref/tags/${upstream_tag}")"
object_type="$(python3 -c 'import json,sys; print(json.load(sys.stdin)["object"]["type"])' <<<"$ref_json")"
object_sha="$(python3 -c 'import json,sys; print(json.load(sys.stdin)["object"]["sha"])' <<<"$ref_json")"
if [[ "$object_type" == "tag" ]]; then
    upstream_sha="$(gh api "repos/openai/codex/git/tags/${object_sha}" --jq .object.sha)"
else
    upstream_sha="$object_sha"
fi
[[ "$upstream_sha" =~ ^[0-9a-f]{40}$ ]] || {
    echo "error: could not resolve $upstream_tag to a commit" >&2
    exit 65
}

if [[ "$mode" == "print" ]]; then
    printf '%s %s %s\n' "$upstream_version" "$upstream_sha" "$upstream_tag"
    exit 0
fi

echo "current:  $current_version @ $UPSTREAM_REF"
echo "upstream: $upstream_version ($upstream_tag) @ $upstream_sha"

version_order="$(python3 - "$upstream_version" "$current_upstream_version" <<'PY'
import sys
candidate = tuple(map(int, sys.argv[1].split(".")))
current = tuple(map(int, sys.argv[2].split(".")))
print((candidate > current) - (candidate < current))
PY
)"
if (( version_order <= 0 )); then
    echo "no newer stable version than $current_upstream_version"
    exit 0
fi

if [[ "$upstream_sha" == "$UPSTREAM_REF" ]]; then
    echo "already pinned to $upstream_tag"
    exit 0
fi

if [[ "$mode" == "check" ]]; then
    echo "pin is behind $upstream_tag"
    exit 1
fi

if [[ "$mode" == "dry-run" ]]; then
    echo "dry-run: would pin $upstream_sha and set version $upstream_version"
    exit 0
fi

python3 - "$repository_root/configuration/upstream.env" "$upstream_sha" <<'PY'
from pathlib import Path
import sys
path = Path(sys.argv[1])
sha = sys.argv[2]
lines = []
replaced = False
for line in path.read_text().splitlines(keepends=True):
    if line.startswith("UPSTREAM_REF="):
        lines.append(f"UPSTREAM_REF={sha}\n")
        replaced = True
    else:
        lines.append(line)
if not replaced:
    raise SystemExit(f"{path} has no UPSTREAM_REF=")
path.write_text("".join(lines))
PY
printf '%s\n' "$upstream_version" >"$repository_root/configuration/version.txt"
echo "pinned UPSTREAM_REF=$upstream_sha"
echo "set version $upstream_version"

# Cheap validation: fetch + apply patches. Does not cross-compile.
make -C "$repository_root" source

read -r v8_version v8_source <<<"$(python3 - "$repository_root/build/src/codex-rs/Cargo.lock" <<'PY'
from pathlib import Path
import sys
import tomllib

lock = tomllib.loads(Path(sys.argv[1]).read_text())
packages = [pkg for pkg in lock.get("package", []) if pkg.get("name") == "v8"]
if len(packages) != 1:
    raise SystemExit(f"error: expected 1 v8 package in Cargo.lock, found {len(packages)}")
pkg = packages[0]
print(pkg.get("version", ""), pkg.get("source", ""))
PY
)"
[[ -n "$v8_version" ]] || {
    echo "error: prepared Cargo.lock has no v8 package" >&2
    exit 65
}

if [[ "$v8_source" == git+*#* ]]; then
    v8_git_spec="${v8_source#git+}"
    rusty_v8_repo="${v8_git_spec%%\?*}"
    rusty_v8_repo="${rusty_v8_repo%%#*}"
    rusty_v8_sha="${v8_git_spec##*#}"
else
    rusty_v8_repo="https://github.com/denoland/rusty_v8.git"
    rusty_v8_slug="${rusty_v8_repo#https://github.com/}"
    rusty_v8_slug="${rusty_v8_slug%.git}"
    v8_ref_json="$(gh api "repos/$rusty_v8_slug/git/ref/tags/v$v8_version")"
    v8_object_type="$(python3 -c 'import json,sys; print(json.load(sys.stdin)["object"]["type"])' <<<"$v8_ref_json")"
    v8_object_sha="$(python3 -c 'import json,sys; print(json.load(sys.stdin)["object"]["sha"])' <<<"$v8_ref_json")"
    if [[ "$v8_object_type" == "tag" ]]; then
        rusty_v8_sha="$(gh api "repos/$rusty_v8_slug/git/tags/$v8_object_sha" --jq .object.sha)"
    else
        rusty_v8_sha="$v8_object_sha"
    fi
fi
[[ "$rusty_v8_repo" == https://github.com/*/* ]] || {
    echo "error: RUSTY_V8_REPO must be an https://github.com URL (got '$rusty_v8_repo')" >&2
    exit 65
}
[[ "$rusty_v8_sha" =~ ^[0-9a-f]{40}$ ]] || {
    echo "error: could not resolve rusty_v8 v$v8_version to a commit (got '$rusty_v8_sha')" >&2
    exit 65
}

python3 - "$repository_root/configuration/upstream.env" "$rusty_v8_repo" "$rusty_v8_sha" <<'PY'
from pathlib import Path
import sys
path = Path(sys.argv[1])
repo = sys.argv[2]
sha = sys.argv[3]
lines = []
found_repo = False
found_ref = False
for line in path.read_text().splitlines(keepends=True):
    if line.startswith("RUSTY_V8_REPO="):
        lines.append(f"RUSTY_V8_REPO={repo}\n")
        found_repo = True
    elif line.startswith("RUSTY_V8_REF="):
        lines.append(f"RUSTY_V8_REF={sha}\n")
        found_ref = True
    else:
        lines.append(line)
if not found_repo or not found_ref:
    raise SystemExit(f"{path} must contain RUSTY_V8_REPO= and RUSTY_V8_REF=")
path.write_text("".join(lines))
PY
echo "updated RUSTY_V8_REPO=$rusty_v8_repo RUSTY_V8_REF=$rusty_v8_sha for v8 $v8_version"

channel="$(python3 - "$repository_root/build/src/codex-rs/rust-toolchain.toml" <<'PY' || true
from pathlib import Path
import sys
text = Path(sys.argv[1]).read_text()
for line in text.splitlines():
    if line.startswith("channel"):
        value = line.split("=", 1)[1].strip().strip('"').strip("'")
        print(value)
        break
PY
)"
if [[ -n "${channel:-}" && "$channel" != "${RUST_TOOLCHAIN:-}" ]]; then
    python3 - "$repository_root/configuration/upstream.env" "$channel" <<'PY'
from pathlib import Path
import sys
path = Path(sys.argv[1])
channel = sys.argv[2]
lines = []
for line in path.read_text().splitlines(keepends=True):
    if line.startswith("RUST_TOOLCHAIN="):
        lines.append(f"RUST_TOOLCHAIN={channel}\n")
    else:
        lines.append(line)
path.write_text("".join(lines))
PY
    echo "updated RUST_TOOLCHAIN=$channel"
fi

echo "ready to tag v$upstream_version"
