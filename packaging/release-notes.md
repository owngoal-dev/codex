[OpenAI Codex](https://github.com/openai/codex) — the terminal coding agent — built for iOS on custom firmware and installed as `codex`.

## Which one do I download?

The architecture field names the **bootstrap layout, not the CPU**. Both packages carry the same arm64 binary.

| your bootstrap | download |
| -------------- | -------- |
| rootless (Dopamine, palera1n rootless) | `@PACKAGE_ID@_@VERSION@_iphoneos-arm64.deb` |
| roothide (RootHide Dopamine) | `@PACKAGE_ID@_@VERSION@_iphoneos-arm64e.deb` |

Not sure? Ask the device: `dpkg --print-architecture`.

Requires **iOS @MIN_IOS_MAJOR@ or later** and a bootstrap that provides a shell. Or add the [OwnGoal Studio repository](https://github.com/owngoal-dev/owngoal-packages) and let your package manager pick.

## Usage

Run `codex` in a terminal on device. Authenticate with ChatGPT or an API key. The browser login uses `uiopen`. Code Mode uses the packaged native `codex-code-mode-host` sidecar.

The iOS launcher adds `--no-daemon` by default to prevent startup from creating
the shared background daemon, which can conflict with existing processes on
iOS. Interactive sessions run without that daemon; features requiring the shared
daemon are unavailable in this mode. You do not need to add the option yourself.

## About this build

Upstream [`openai/codex@@UPSTREAM_SHORT@`](https://github.com/openai/codex/commit/@UPSTREAM_REF@), plus the patches that port it to an iOS userspace on custom firmware. The binary is a Rust executable: it is **not** linked with libvroot, so it has to probe for the bootstrap's shell instead of trusting `/bin/sh`. See [`patches/`](https://github.com/owngoal-dev/codex/tree/@TAG@/patches).

Verify your download against `SHA256SUMS`.

**Full changelog**: https://github.com/owngoal-dev/codex/commits/@TAG@

This build follows the newest stable Codex release and includes native package
details with release notes in Sileo. Dependency patches tolerate unrelated
upstream manifest additions.
CLI startup derives the RootHide physical bootstrap root directly from its
executable path (with `.jbroot`, `libroothide.dylib`, and `libroot.dylib`
fallbacks, removing the hard `libroot.dylib` runtime dependency), repairs unset
or non-executable `SHELL`, and probes the bootstrap POSIX shell in shell
fallback, hooks, and daemon install locking.
RootHide device validation is pending; a successful build is not a claim that
all interactive runtime paths have been tested.
