"""Apply semantic, drift-tolerant iOS Cargo manifest adjustments.

Cargo.toml dependency declarations move and change versions frequently upstream.
Applying these iOS-only adjustments semantically (verified via tomllib) avoids
brittle context diffs while failing loudly if upstream changes the structure
in an unexpected way:

1. Strip the Linux-only `wayland-data-control` feature from workspace `arboard`
   in `codex-rs/Cargo.toml`, and preserve it on Linux in
   `codex-rs/tui/Cargo.toml` while excluding Linux from the non-Android
   `arboard` fallback table.
2. Move `mxc-sdk` in `codex-rs/mxc-sandbox/Cargo.toml` out of unconditional
   `[dependencies]` into `[target.'cfg(not(target_os = "ios"))'.dependencies]`,
   because `mxc-sdk` gates `mxc_engine::run` to windows/linux/macos and is
   unused by non-Windows production builds of `codex-mxc-sandbox`.
"""
from __future__ import annotations

from pathlib import Path
import re
import sys
import tomllib

HEADER_RE = re.compile(r"^\s*(\[(?!\[).*?\])\s*(?:#.*)?$")
LINUX_TARGET = 'cfg(target_os = "linux")'
NOT_ANDROID_TARGET = 'cfg(not(target_os = "android"))'
NOT_ANDROID_OR_LINUX_TARGET = 'cfg(not(any(target_os = "android", target_os = "linux")))'
NOT_IOS_TARGET = 'cfg(not(target_os = "ios"))'

LINUX_DEPS_HEADER = f"[target.'{LINUX_TARGET}'.dependencies]"
NOT_ANDROID_DEPS_HEADER = f"[target.'{NOT_ANDROID_TARGET}'.dependencies]"
NOT_ANDROID_OR_LINUX_DEPS_HEADER = f"[target.'{NOT_ANDROID_OR_LINUX_TARGET}'.dependencies]"
NOT_IOS_DEPS_HEADER = f"[target.'{NOT_IOS_TARGET}'.dependencies]"


def _split_sections(text: str) -> list[tuple[str | None, list[str]]]:
    sections: list[tuple[str | None, list[str]]] = [(None, [])]
    for line in text.splitlines(keepends=True):
        match = HEADER_RE.match(line)
        if match:
            sections.append((match.group(1), [line]))
        else:
            sections[-1][1].append(line)
    return sections


def _join_sections(sections: list[tuple[str | None, list[str]]]) -> str:
    return "".join("".join(lines) for _, lines in sections)


def _find_key_span(lines: list[str], key: str) -> tuple[int, int] | None:
    pattern = re.compile(rf"^\s*{re.escape(key)}\s*=")
    for start, line in enumerate(lines):
        if start == 0 and HEADER_RE.match(line):
            continue
        if not pattern.match(line):
            continue
        end = start + 1
        balance = _bracket_balance(line)
        while balance > 0 and end < len(lines):
            balance += _bracket_balance(lines[end])
            end += 1
        return start, end
    return None


def _bracket_balance(line: str) -> int:
    in_string: str | None = None
    escaped = False
    balance = 0
    for ch in line:
        if in_string is not None:
            if in_string == '"' and ch == "\\" and not escaped:
                escaped = True
                continue
            if ch == in_string and not escaped:
                in_string = None
            escaped = False
            continue
        if ch == "#":
            break
        if ch in ('"', "'"):
            in_string = ch
        elif ch in "{[":
            balance += 1
        elif ch in "}]":
            balance -= 1
    return balance


def _append_entry_to_section(lines: list[str], entry_lines: list[str]) -> None:
    insert_at = len(lines)
    while insert_at > 1 and lines[insert_at - 1].strip() == "":
        insert_at -= 1
    if insert_at > 0 and not lines[insert_at - 1].endswith("\n"):
        lines[insert_at - 1] += "\n"
    normalized = [
        line if line.endswith("\n") else line + "\n"
        for line in entry_lines
    ]
    lines[insert_at:insert_at] = normalized


def _insert_section_before_dev_deps(
    sections: list[tuple[str | None, list[str]]],
    header: str,
    body_lines: list[str],
) -> None:
    new_lines = [f"{header}\n"] + [
        line if line.endswith("\n") else line + "\n"
        for line in body_lines
    ]
    for index, (sec_header, _) in enumerate(sections):
        if sec_header == "[dev-dependencies]":
            prev_lines = sections[index - 1][1]
            if prev_lines and prev_lines[-1].strip() != "":
                if not prev_lines[-1].endswith("\n"):
                    prev_lines[-1] += "\n"
                prev_lines.append("\n")
            new_lines.append("\n")
            sections.insert(index, (header, new_lines))
            return
    last_lines = sections[-1][1]
    if last_lines and last_lines[-1].strip() != "":
        if not last_lines[-1].endswith("\n"):
            last_lines[-1] += "\n"
        last_lines.append("\n")
    sections.append((header, new_lines))


def _strip_feature_from_decl(decl: str, feature: str) -> str:
    quoted = re.escape(f'"{feature}"')
    # Remove feature from a features = [...] array while keeping any other features.
    def replace_features(match: re.Match[str]) -> str:
        prefix, body, suffix = match.group(1), match.group(2), match.group(3)
        items = re.findall(r'"[^"]*"|\'[^\']*\'', body)
        remaining = [item for item in items if item.strip("\"'") != feature]
        if not remaining:
            return f"{prefix}{suffix}"
        return f"{prefix}{', '.join(remaining)}{suffix}"

    updated = re.sub(
        r"(features\s*=\s*\[)([^\]]*)(\])",
        replace_features,
        decl,
        count=1,
    )
    # Clean up empty features = [] if no other features remained.
    updated = re.sub(r",\s*features\s*=\s*\[\s*\]", "", updated)
    updated = re.sub(r"features\s*=\s*\[\s*\]\s*,\s*", "", updated)
    # Ensure we actually removed the feature.
    if re.search(quoted, updated):
        raise ValueError(f"failed to remove feature {feature!r} from declaration: {decl.strip()}")
    return updated


def patch_workspace_arboard(text: str) -> tuple[str, bool]:
    data = tomllib.loads(text)
    arboard = data.get("workspace", {}).get("dependencies", {}).get("arboard")
    if not isinstance(arboard, dict):
        return text, False
    features = arboard.get("features")
    if not isinstance(features, list) or "wayland-data-control" not in features:
        return text, False

    sections = _split_sections(text)
    matches = [
        (index, lines)
        for index, (header, lines) in enumerate(sections)
        if header == "[workspace.dependencies]"
    ]
    if len(matches) != 1:
        raise ValueError(f"expected 1 [workspace.dependencies] section, found {len(matches)}")

    _, lines = matches[0]
    span = _find_key_span(lines, "arboard")
    if span is None:
        raise ValueError("could not locate arboard declaration in [workspace.dependencies]")
    start, end = span
    original_decl = "".join(lines[start:end])
    patched_decl = _strip_feature_from_decl(original_decl, "wayland-data-control")
    lines[start:end] = patched_decl.splitlines(keepends=True)

    updated = _join_sections(sections)
    updated_data = tomllib.loads(updated)
    updated_arboard = updated_data["workspace"]["dependencies"]["arboard"]
    updated_features = (
        updated_arboard.get("features", []) if isinstance(updated_arboard, dict) else []
    )
    if "wayland-data-control" in updated_features:
        raise ValueError("wayland-data-control remained in [workspace.dependencies].arboard")
    expected_features = [f for f in features if f != "wayland-data-control"]
    if updated_features != expected_features:
        raise ValueError(
            f"unexpected arboard features after patch: {updated_features!r} != {expected_features!r}"
        )
    return updated, True


def patch_tui_arboard(text: str, workspace_stripped: bool) -> tuple[str, bool]:
    data = tomllib.loads(text)
    targets = data.get("target", {})
    linux_deps = targets.get(LINUX_TARGET, {}).get("dependencies", {})
    not_android_deps = targets.get(NOT_ANDROID_TARGET, {}).get("dependencies", {})
    not_android_or_linux_deps = targets.get(NOT_ANDROID_OR_LINUX_TARGET, {}).get(
        "dependencies", {}
    )

    linux_has_wayland = (
        isinstance(linux_deps.get("arboard"), dict)
        and "wayland-data-control" in linux_deps["arboard"].get("features", [])
    )
    already_split = (
        linux_has_wayland
        and "arboard" not in not_android_deps
        and "arboard" in not_android_or_linux_deps
    )
    if already_split:
        return text, False
    if not workspace_stripped and "arboard" not in not_android_deps:
        return text, False

    sections = _split_sections(text)

    # 1. Ensure Linux target keeps arboard with wayland-data-control.
    if not linux_has_wayland:
        if "arboard" in linux_deps:
            raise ValueError(
                "tui/Cargo.toml already defines a custom Linux arboard entry without wayland-data-control"
            )
        linux_entry = ['arboard = { workspace = true, features = ["wayland-data-control"] }\n']
        linux_section = next(
            (lines for header, lines in sections if header == LINUX_DEPS_HEADER),
            None,
        )
        if linux_section is not None:
            _append_entry_to_section(linux_section, linux_entry)
        else:
            _insert_section_before_dev_deps(sections, LINUX_DEPS_HEADER, linux_entry)

    # 2. Exclude Linux from the non-Android arboard table without disturbing sibling deps.
    if "arboard" in not_android_deps:
        section_index = next(
            (index for index, (header, _) in enumerate(sections) if header == NOT_ANDROID_DEPS_HEADER),
            None,
        )
        if section_index is None:
            raise ValueError(f"could not locate {NOT_ANDROID_DEPS_HEADER} in tui/Cargo.toml")
        _, lines = sections[section_index]
        if list(not_android_deps.keys()) == ["arboard"]:
            lines[0] = lines[0].replace(
                NOT_ANDROID_DEPS_HEADER,
                NOT_ANDROID_OR_LINUX_DEPS_HEADER,
                1,
            )
            sections[section_index] = (NOT_ANDROID_OR_LINUX_DEPS_HEADER, lines)
        else:
            span = _find_key_span(lines, "arboard")
            if span is None:
                raise ValueError(f"could not locate arboard in {NOT_ANDROID_DEPS_HEADER}")
            start, end = span
            arboard_lines = lines[start:end]
            del lines[start:end]
            combined_section = next(
                (
                    sec_lines
                    for header, sec_lines in sections
                    if header == NOT_ANDROID_OR_LINUX_DEPS_HEADER
                ),
                None,
            )
            if combined_section is not None:
                _append_entry_to_section(combined_section, arboard_lines)
            else:
                _insert_section_before_dev_deps(
                    sections,
                    NOT_ANDROID_OR_LINUX_DEPS_HEADER,
                    arboard_lines,
                )

    updated = _join_sections(sections)
    updated_data = tomllib.loads(updated)
    updated_targets = updated_data.get("target", {})
    updated_linux = updated_targets.get(LINUX_TARGET, {}).get("dependencies", {}).get("arboard")
    if not (
        isinstance(updated_linux, dict)
        and "wayland-data-control" in updated_linux.get("features", [])
    ):
        raise ValueError("tui/Cargo.toml Linux target lost arboard wayland-data-control")
    if "arboard" in updated_targets.get(NOT_ANDROID_TARGET, {}).get("dependencies", {}):
        raise ValueError("tui/Cargo.toml still has arboard in non-Android table")
    updated_non_linux = (
        updated_targets.get(NOT_ANDROID_OR_LINUX_TARGET, {})
        .get("dependencies", {})
        .get("arboard")
    )
    if updated_non_linux is None:
        raise ValueError("tui/Cargo.toml is missing non-Android/non-Linux arboard entry")
    return updated, True


def patch_mxc_sandbox(text: str) -> tuple[str, bool]:
    data = tomllib.loads(text)
    deps = data.get("dependencies", {})
    if "mxc-sdk" not in deps:
        return text, False
    expected_value = deps["mxc-sdk"]

    sections = _split_sections(text)
    dep_sections = [
        lines for header, lines in sections if header == "[dependencies]"
    ]
    if len(dep_sections) != 1:
        raise ValueError(f"expected 1 [dependencies] section in mxc-sandbox, found {len(dep_sections)}")

    dep_lines = dep_sections[0]
    span = _find_key_span(dep_lines, "mxc-sdk")
    if span is None:
        raise ValueError("could not locate mxc-sdk in mxc-sandbox [dependencies]")
    start, end = span
    mxc_lines = dep_lines[start:end]
    del dep_lines[start:end]

    not_ios_section = next(
        (lines for header, lines in sections if header == NOT_IOS_DEPS_HEADER),
        None,
    )
    if not_ios_section is not None:
        _append_entry_to_section(not_ios_section, mxc_lines)
    else:
        _insert_section_before_dev_deps(sections, NOT_IOS_DEPS_HEADER, mxc_lines)

    updated = _join_sections(sections)
    updated_data = tomllib.loads(updated)
    if "mxc-sdk" in updated_data.get("dependencies", {}):
        raise ValueError("mxc-sdk remained in unconditional [dependencies]")
    actual_value = (
        updated_data.get("target", {})
        .get(NOT_IOS_TARGET, {})
        .get("dependencies", {})
        .get("mxc-sdk")
    )
    if actual_value != expected_value:
        raise ValueError(
            f"mxc-sdk value changed after moving to non-iOS target: {actual_value!r} != {expected_value!r}"
        )
    return updated, True


def patch_tree(work_dir: Path) -> None:
    workspace_manifest = work_dir / "codex-rs/Cargo.toml"
    tui_manifest = work_dir / "codex-rs/tui/Cargo.toml"
    mxc_manifest = work_dir / "codex-rs/mxc-sandbox/Cargo.toml"

    pending_writes: list[tuple[Path, str]] = []

    workspace_text = workspace_manifest.read_text()
    new_workspace, workspace_changed = patch_workspace_arboard(workspace_text)
    if workspace_changed:
        pending_writes.append((workspace_manifest, new_workspace))

    tui_text = tui_manifest.read_text()
    new_tui, tui_changed = patch_tui_arboard(tui_text, workspace_changed)
    if tui_changed:
        pending_writes.append((tui_manifest, new_tui))

    if mxc_manifest.is_file():
        mxc_text = mxc_manifest.read_text()
        new_mxc, mxc_changed = patch_mxc_sandbox(mxc_text)
        if mxc_changed:
            pending_writes.append((mxc_manifest, new_mxc))

    for path, content in pending_writes:
        path.write_text(content)
        print(f"adjusted manifest {path.relative_to(work_dir)}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(f"usage: {sys.argv[0]} <work-dir>")
    try:
        patch_tree(Path(sys.argv[1]).resolve())
    except (OSError, ValueError, tomllib.TOMLDecodeError) as error:
        sys.exit(f"error: {error}")
