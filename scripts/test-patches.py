"""Check source patch tooling and semantic iOS manifest adjustments without downloading upstream."""
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest

ROOT = Path(__file__).resolve().parent.parent
APPLY_PATCH = ROOT / "scripts/apply-patch.py"
PATCH_MANIFESTS = ROOT / "scripts/patch-ios-manifests.py"

BEFORE = 'example-crate = { version = "1.0", features = ["linux-only"] }'
AFTER = 'example-crate = { version = "1.0" }'
SAMPLE_ZERO_CONTEXT_PATCH = f"""diff --git a/codex-rs/Cargo.toml b/codex-rs/Cargo.toml
--- a/codex-rs/Cargo.toml
+++ b/codex-rs/Cargo.toml
@@ -1,1 +1,1 @@
-{BEFORE}
+{AFTER}
"""


class ApplyPatchTests(unittest.TestCase):
    def apply(self, source, patch_text=SAMPLE_ZERO_CONTEXT_PATCH):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", "--quiet", directory], check=True)
            manifest = root / "codex-rs/Cargo.toml"
            manifest.parent.mkdir()
            if source is not None:
                manifest.write_text(source)
            patch = root / "test.patch"
            patch.write_text(patch_text)
            result = subprocess.run(
                [sys.executable, str(APPLY_PATCH), str(root), str(patch)],
                text=True,
                cwd=root,
                capture_output=True,
            )
            return result, manifest.read_text()

    def test_unrelated_dependency_changes_and_relocation(self):
        for prefix in ("", "\n" * 400):
            with self.subTest(lines=prefix.count("\n")):
                source = (
                    prefix + '[workspace.dependencies]\nnew-crate = "2"\n'
                    + BEFORE + '\nnext-crate = "999"\n'
                )
                result, actual = self.apply(source)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(actual, source.replace(BEFORE, AFTER))

    def test_new_file_patch(self):
        patch = """diff --git a/codex-rs/Cargo.toml b/codex-rs/Cargo.toml
new file mode 100644
--- /dev/null
+++ b/codex-rs/Cargo.toml
@@ -0,0 +1 @@
+[workspace]
"""
        result, actual = self.apply(None, patch)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(actual, "[workspace]\n")
        result, actual = self.apply(
            BEFORE + "\n",
            SAMPLE_ZERO_CONTEXT_PATCH + patch.replace("Cargo.toml", "Added.toml"),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(actual, AFTER + "\n")

    def test_ambiguous_declaration_fails_without_modifying_source(self):
        source = BEFORE + "\n" + BEFORE + "\n"
        result, actual = self.apply(source)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("2 matches", result.stderr)
        self.assertEqual(actual, source)

    def test_incompatible_declaration_fails_without_modifying_source(self):
        source = BEFORE.replace('"1.0"', '"2.0"') + "\n"
        result, actual = self.apply(source)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(actual, source)


class SemanticManifestPatchTests(unittest.TestCase):
    def run_manifest_patch(self, workspace_toml: str, tui_toml: str, mxc_toml: str | None = None):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace_path = root / "codex-rs/Cargo.toml"
            tui_path = root / "codex-rs/tui/Cargo.toml"
            workspace_path.parent.mkdir(parents=True)
            tui_path.parent.mkdir(parents=True)
            workspace_path.write_text(workspace_toml)
            tui_path.write_text(tui_toml)
            mxc_path = root / "codex-rs/mxc-sandbox/Cargo.toml"
            if mxc_toml is not None:
                mxc_path.parent.mkdir(parents=True)
                mxc_path.write_text(mxc_toml)

            result = subprocess.run(
                [sys.executable, str(PATCH_MANIFESTS), str(root)],
                text=True,
                capture_output=True,
            )
            outputs = {
                "workspace": workspace_path.read_text(),
                "tui": tui_path.read_text(),
                "mxc": mxc_path.read_text() if mxc_path.exists() else None,
            }
            if result.returncode == 0:
                # Re-running must be idempotent.
                second = subprocess.run(
                    [sys.executable, str(PATCH_MANIFESTS), str(root)],
                    text=True,
                    capture_output=True,
                )
                self.assertEqual(second.returncode, 0, second.stderr)
                self.assertEqual(workspace_path.read_text(), outputs["workspace"])
                self.assertEqual(tui_path.read_text(), outputs["tui"])
                if mxc_path.exists():
                    self.assertEqual(mxc_path.read_text(), outputs["mxc"])
            return result, outputs

    def test_arboard_version_and_feature_drift(self):
        for decl, expected_features in (
            ('arboard = { version = "3", features = ["wayland-data-control"] }', None),
            ('arboard = { version = "3.7", features = ["wayland-data-control"] }', None),
            (
                'arboard = { version = "4.2.1", features = ["image-data", "wayland-data-control"] }',
                ["image-data"],
            ),
        ):
            with self.subTest(decl=decl):
                workspace = f"[workspace.dependencies]\nfoo = \"1\"\n{decl}\nbar = \"2\"\n"
                tui = (
                    '[package]\nname = "codex-tui"\n\n'
                    '[target.\'cfg(target_os = "linux")\'.dependencies]\n'
                    'nix = "0.99.0"\n'
                    'zbus = "5.0.0"\n\n'
                    '[target.\'cfg(not(target_os = "android"))\'.dependencies]\n'
                    'arboard = { workspace = true }\n'
                )
                result, out = self.run_manifest_patch(workspace, tui)
                self.assertEqual(result.returncode, 0, result.stderr)

                ws_data = tomllib.loads(out["workspace"])
                arboard = ws_data["workspace"]["dependencies"]["arboard"]
                self.assertEqual(arboard.get("features"), expected_features)

                tui_data = tomllib.loads(out["tui"])
                linux_arboard = tui_data["target"]['cfg(target_os = "linux")']["dependencies"]["arboard"]
                self.assertEqual(linux_arboard, {"workspace": True, "features": ["wayland-data-control"]})
                self.assertNotIn('cfg(not(target_os = "android"))', tui_data["target"])
                non_linux_arboard = tui_data["target"][
                    'cfg(not(any(target_os = "android", target_os = "linux")))'
                ]["dependencies"]["arboard"]
                self.assertEqual(non_linux_arboard, {"workspace": True})

    def test_tui_preserves_sibling_non_android_dependencies(self):
        workspace = '[workspace.dependencies]\narboard = { version = "3.7", features = ["wayland-data-control"] }\n'
        tui = (
            '[package]\nname = "codex-tui"\n\n'
            '[target.\'cfg(not(target_os = "android"))\'.dependencies]\n'
            'other-crate = "1.0"\n'
            'arboard = { workspace = true }\n\n'
            '[dev-dependencies]\n'
            'insta = "1"\n'
        )
        result, out = self.run_manifest_patch(workspace, tui)
        self.assertEqual(result.returncode, 0, result.stderr)

        tui_data = tomllib.loads(out["tui"])
        self.assertEqual(
            tui_data["target"]['cfg(not(target_os = "android"))']["dependencies"],
            {"other-crate": "1.0"},
        )
        self.assertEqual(
            tui_data["target"]['cfg(target_os = "linux")']["dependencies"]["arboard"],
            {"workspace": True, "features": ["wayland-data-control"]},
        )
        self.assertEqual(
            tui_data["target"]['cfg(not(any(target_os = "android", target_os = "linux")))']["dependencies"]["arboard"],
            {"workspace": True},
        )

    def test_mxc_sandbox_moves_mxc_sdk_without_neighbor_context(self):
        workspace = '[workspace.dependencies]\narboard = { version = "3.7" }\n'
        tui = '[package]\nname = "codex-tui"\n'
        mxc = (
            '[package]\nname = "codex-mxc-sandbox"\n\n'
            '[dependencies]\n'
            'anyhow = { workspace = true }\n'
            'mxc-sdk = { workspace = true }\n'
            'serde = { workspace = true }\n\n'
            '[target.\'cfg(windows)\'.dependencies]\n'
            'windows-sys = { workspace = true, features = ["Totally_New_Feature"] }\n\n'
            '[dev-dependencies]\n'
            'tempfile = { workspace = true }\n'
        )
        result, out = self.run_manifest_patch(workspace, tui, mxc)
        self.assertEqual(result.returncode, 0, result.stderr)

        mxc_data = tomllib.loads(out["mxc"])
        self.assertNotIn("mxc-sdk", mxc_data["dependencies"])
        self.assertEqual(
            mxc_data["target"]['cfg(not(target_os = "ios"))']["dependencies"]["mxc-sdk"],
            {"workspace": True},
        )

    def test_mxc_sandbox_already_windows_gated_is_noop(self):
        workspace = '[workspace.dependencies]\narboard = { version = "3.7" }\n'
        tui = '[package]\nname = "codex-tui"\n'
        mxc = (
            '[package]\nname = "codex-mxc-sandbox"\n\n'
            '[dependencies]\n'
            'anyhow = { workspace = true }\n\n'
            '[target.\'cfg(windows)\'.dependencies]\n'
            'mxc-sdk = { workspace = true }\n'
        )
        result, out = self.run_manifest_patch(workspace, tui, mxc)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(out["mxc"], mxc)

    def test_custom_linux_arboard_conflict_leaves_files_untouched(self):
        workspace = '[workspace.dependencies]\narboard = { version = "3.7", features = ["wayland-data-control"] }\n'
        tui = (
            '[package]\nname = "codex-tui"\n\n'
            '[target.\'cfg(target_os = "linux")\'.dependencies]\n'
            'arboard = { workspace = true }\n\n'
            '[target.\'cfg(not(target_os = "android"))\'.dependencies]\n'
            'arboard = { workspace = true }\n'
        )
        result, out = self.run_manifest_patch(workspace, tui)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(out["workspace"], workspace)
        self.assertEqual(out["tui"], tui)


if __name__ == "__main__":
    unittest.main()
