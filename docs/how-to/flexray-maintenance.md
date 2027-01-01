# FlexRay branch maintenance (agent checklist)

This fork (`cschmittiey/StarPilot`) carries thomasfifer's FlexRay (Volvo/Polestar FlexRay box)
work on top of the canonical StarPilot `stable` branch. Read this before syncing with tfife's
branches or with StarPilot stable.

## Branch model (do not drift from this)

- Fork: `cschmittiey/StarPilot`
- Remotes:
  - `origin` = `https://github.com/cschmittiey/StarPilot.git` (this fork)
  - `upstream` = `https://github.com/StarPilotHQ/StarPilot.git` (canonical StarPilot: use `stable`, `testing`)
  - `tfife` = `https://github.com/thomasfifer/StarPilot.git` (FlexRay author: `flexray-dev`,
    `flexray-stop-sign`, `flexray-harness-box`)
- Branches in this fork:
  - `stable`: exact mirror of `upstream/stable`. Never commit here; only force-push it forward
    when mirroring a new upstream stable release.
  - `flexray-dev`: `stable` plus a linear FlexRay patch stack rebased on each new stable. This is
    the branch devices install.

WARNING: `thomasfifer/StarPilot`'s `stable` and `StarPilot` branches are on an unrelated history
lineage (no merge-base with the real StarPilot `stable` or with `flexray-dev`). They are stale;
never merge, rebase from, or treat them as upstream. Only `tfife/flexray-*` branches share the
real upstream history.

The patch stack is: tf's source commits cherry-picked with `-x` (author = Thomas Fifer, with a
`(cherry picked from commit <tf-sha>)` trailer), our own small source/docs commits, and finally
one artifact commit (author Ellie, `Co-Authored-By: jade <jade@ellie.mx>`) that rebuilds device
artifacts and regenerates `prebuilt.json`.

## Invariants to check before pushing `flexray-dev`

- `git merge-base --is-ancestor upstream/stable origin/flexray-dev` is true (linear on stable, no merge commits).
- `git log --oneline upstream/stable..origin/flexray-dev` lists only the FlexRay patch stack; tf's
  source commits carry `(cherry picked from commit ...)` trailers; the artifact commit is at the tip
  (or at least HEAD has a fresh receipt).
- The empty `prebuilt` marker file still exists and is untouched.
- `python3 tools/ci/check_prebuilt_receipt.py --revision HEAD` prints
  `Committed prebuilt receipt matches <sha>`.
- `scripts/lint/lint.sh` passes (ruff, ty, workflow/shell checks).
- The FlexRay tests below pass.

## Task A - fold in new commits from tfife's FlexRay branches

1. `git fetch origin --prune`
2. `git fetch tfife flexray-dev flexray-stop-sign flexray-harness-box`
3. Find commits not yet in our stack. Our branch is rebased, so compare by patch-id and the
   cherry-pick trailers, not raw ancestry:
   - `git log --oneline origin/flexray-dev | grep 'cherry picked from commit'` lists tf's shas already applied
   - `git cherry -v origin/flexray-dev tfife/flexray-dev` (lines starting `+` are not yet applied)
   - `git log --oneline tfife/flexray-dev` for the full order
4. Classify each new tf commit:
   - SOURCE patch (opendbc DBC/car/safety, `openpilot/cereal/*.capnp`, pandad, panda board, Python/UI):
     cherry-pick onto our `flexray-dev` with `git cherry-pick -x <sha>` in chronological order.
   - BUILD ARTIFACT commit (subject `update prebuilt receipt`, `rebuild panda binaries`,
     `rebuild cereal ...`; diff is only generated/binary files and `prebuilt.json`): do NOT
     cherry-pick. Rebuilt in Task C instead.
   - `tfife/flexray-stop-sign` is experimental work on top of `flexray-dev` (lead-vehicle spoof,
     FlexRay logging, DBC work, frame 32 split, ...). Do not fold it in unless Ellie asks; if she
     does, treat its source commits like any other source patch.
5. Resolve conflicts per the rules below. Keep tf's authorship and the `-x` trailer.
6. Rebuild artifacts (Task C) into one new commit on top.
7. Verify (Task D) and push with `git push --force-with-lease origin flexray-dev`.

## Task B - move onto a newer StarPilot stable release

1. `git fetch origin --prune && git fetch upstream stable testing`
2. Inspect the new stable: `git log --oneline origin/stable..upstream/stable`; find the release
   bump commit (`Bump Stable to StarPilot X.Y.Z`) and read the version from
   `openpilot/starpilot/ui/brand.py` (`DISPLAY_VERSION`) on `upstream/stable`. `upstream/testing`
   runs ahead of stable; target `stable` unless Ellie asks otherwise.
3. Mirror stable to our fork: `git push origin upstream/stable:refs/heads/stable --force-with-lease`.
   (Pushes to `stable` also trigger the fork's CI workflows; they are not needed for this work and
   can be cancelled.)
4. Rebase the stack: `git checkout flexray-dev && git rebase upstream/stable`.
   All our commits sit on the previous stable tip, so a plain rebase replays them. If upstream
   rewrote `stable`, save the old tip first and use
   `git rebase --onto upstream/stable <old-stable-tip> flexray-dev`.
5. Resolve conflicts per the rules below; `git rebase --continue`.
6. Rebuild artifacts (Task C) into a new artifact commit (squash the previous artifact commit into
   it, e.g. `git commit --fixup` + `rebase -i --autosquash`, or reset it and rebuild once).
7. Verify (Task D) and push with `git push --force-with-lease origin flexray-dev`.

## Conflict resolution rules

- `openpilot/cereal/custom.capnp`: capnp field ordinals are append-only and unique per struct.
  Upstream may take ordinals tf used. Check the highest ordinal in the struct and renumber our new
  fields to the next free numbers in declaration order; never reuse/reorder existing ordinals.
  Example (Dec 2026 sync): `leftSignalLamp` / `rightSignalLamp` / `signalLampsValid` moved from
  `@43/@44/@45` to `@45/@46/@47` after stable added `preapRadarStatus @43`, `preapFollowDial @44`.
- Generated capnp C++ (`openpilot/cereal/gen/cpp/custom.capnp.c++`, `.h`) and `libcereal.a`: never
  hand-merge; let Task C rebuild them from `custom.capnp`.
- `openpilot/selfdrive/car/card.py`: keep upstream's surrounding variables/helpers; our branch adds
  an `elif brand == 'volvo':` companion compose branch next to mazda/hyundai. Port upstream
  companion additions (e.g. the `brake_lights` block) alongside it, using the current time variable
  (`car_state_ns`, not `int(cs_send.logMonoTime)`).
- `openpilot/selfdrive/pandad/pandad.cc` and panda IO: upstream refactors panda/paired IO; keep the
  FlexRay rate-follower hooks (send/recv/panda-states) aligned with current signatures and fields.
  Rebuild pandad and run its native tests.
- `panda/board/main.c` and safety headers: keep `obd_can_routing` / `CAN_MODE_OBD_CAN2` plus the
  FlexRay safety mode merged with upstream safety changes; rebuild firmware and run Volvo safety tests.
- `openpilot/starpilot/ui/*`: keep both upstream UI changes (border options, runtime snapshot) and
  our `BorderSignals.lamps` / signal-lamp plumbing; preserve dataclass `replace(...)` updates for
  new fields. Follow ty type checking; narrow optionals explicitly (`is not None`), no suppressions.
- `opendbc_repo/opendbc/car/car_helpers.py`, `opendbc/car/volvo/discovery.py`: auto fingerprinting
  must detect a FlexRay box on the OBD pins and still detect the legacy normal CAN harness. Keep
  the OBD mux state and caching paths correct when touching discovery.
- Binary/generated conflicts (`openpilot/cereal/gen/cpp/*`, `openpilot/cereal/libcereal.a`,
  `openpilot/selfdrive/pandad/pandad*`, `panda/board/obj/*`, `panda/tests/libpanda/libpanda.so`,
  `prebuilt.json`, and the tracked `.a`/`.o` files they link): never resolve by hand. During
  conflict resolution take upstream's copy (`git checkout --theirs <path>` while rebasing) and let
  Task C rebuild.

## Task C - rebuild device artifacts and the prebuilt receipt

Every source/test change alters the protected inventory hashed by `prebuilt.json`, so the receipt
must be regenerated after the last source change and committed with the rebuilt artifacts.

Fast path (comma device or AGNOS/aarch64 native build env):

```sh
./build   # complete device build; verifies artifacts, writes prebuilt.json, touches prebuilt
```

Off-device Linux/ARM64 path (laptop container or arm64 CI): a full `./build` needs the QCOM model
artifact package in `.cache/qcom-artifact-package` (only produced on a device). Without it, build
only the artifacts the FlexRay patches can affect:

```sh
scripts/laptop_device_build.sh setup      # once per checkout: host venv + container image + AGNOS sysroot

# Pitfall (Jan 2027): tools/laptop_device_build/Dockerfile pins uv 0.12.5, but pyproject.toml uses
# `package = false` which needs uv >= 0.14. The container also has an old uv 0.5.7 in
# /home/batman/.local/bin that shadows /usr/local/bin/uv. If container `uv sync` fails with
# "unknown field `package`", update the image first:
#   cat > /tmp/Dockerfile.uv <<'DOCKER'
#   FROM openpilot-local-arm64-builder:latest
#   RUN /usr/bin/python3 -m pip install --no-cache-dir --break-system-packages uv==0.14.0 && ln -sf /usr/local/bin/uv /home/batman/.local/bin/uv
#   DOCKER
#   docker buildx build --load --platform linux/arm64 -f /tmp/Dockerfile.uv -t openpilot-local-arm64-builder:latest /tmp

targets=(openpilot/cereal/libcereal.a openpilot/selfdrive/pandad/pandad panda/tests/libpanda/libpanda.so)
while IFS= read -r f; do
  [[ "$f" == panda/board/obj/.placeholder ]] || targets+=("$f")
done < <(git ls-files panda/board/obj)
scripts/laptop_device_build.sh scons --no-scrub -j4 "${targets[@]}"

git add -u    # stage artifacts BEFORE running prebuilt_manifest
python3 openpilot/common/prebuilt_manifest.py .
git add prebuilt.json
git commit -m "Rebuild FlexRay prebuilt artifacts for StarPilot X.Y.Z

Co-Authored-By: jade <jade@ellie.mx>"
python3 tools/ci/check_prebuilt_receipt.py --revision HEAD
```

Notes:
- Building pandad also rebuilds its tracked static libs/objects (e.g. `openpilot/selfdrive/pandad/*.o`,
  `libpanda.a`, `openpilot/common/libcommon.a`, `msgq_repo/libmsgq.a`,
  `openpilot/cereal/libsocketmaster.a`) and panda firmware rebuilds every tracked
  `panda/board/obj/*` (including the `panda_paired*` variants). `git add -u` captures them all.
- Stage tracked files (`git add -u`) BEFORE running `prebuilt_manifest.py`; it hashes index paths
  against working tree contents, and the receipt must equal the committed tree's protected inventory.
- Do not commit untracked build junk; never delete or touch the `prebuilt` marker.
- `panda/board/obj/gitversion.h` and `version` embed the HEAD short hash from before the artifact
  commit; that is expected.
- Never push a tip where `check_prebuilt_receipt.py --revision HEAD` fails.

## Task D - verification

1. Lint/static: `scripts/lint/lint.sh`.
2. Targeted FlexRay tests (host setup via `tools/setup_dependencies.sh` / `./test`):
   - `./dev pytest opendbc_repo/opendbc/car/tests/test_flexray_box.py opendbc_repo/opendbc/car/volvo/tests/test_flexray_box.py opendbc_repo/opendbc/car/volvo/tests/test_selected_discovery.py opendbc_repo/opendbc/car/volvo/tests/test_cma_freeze.py`
   - `./dev pytest opendbc_repo/opendbc/safety/tests/test_volvo_cma_flexray_box.py`
   - `./dev pytest openpilot/starpilot/car/volvo/tests/test_dashboard.py openpilot/starpilot/ui/tests/test_onroad_border.py`
   - build and run native `openpilot/selfdrive/pandad/tests/test_flexray_box_rate`
   - `./test` for the focused suite (`./test --full` for everything)
3. Receipt/artifact checks:
   - `python3 tools/ci/check_prebuilt_receipt.py --revision HEAD`
   - `python3 -c 'from pathlib import Path; assert b"starting pandad (comma hardware)" in Path("openpilot/selfdrive/pandad/pandad").read_bytes()'`
4. On GitHub (this fork): run the `tests` workflow on `flexray-dev` and confirm all jobs are green.
5. Push: `git push --force-with-lease origin flexray-dev`.

## Installer hosting

`ps2.ellie.mx` serves a 3.5 KB StarPilot static installer launcher adapted for this fork's
`flexray-dev` branch (dusk `ps2.service`, 127.0.0.1:8769, site `~/services/ps2/site/installer`).
`sp.ellie.mx` does the same for thomasfifer's branch (dusk `sp.service`, 127.0.0.1:8768).
The launcher is the upstream `https://install.firestar.link/testing` AArch64 ELF with its embedded
bash script slot patched (same file size/offsets, 2811-byte script slot at offset 361 before
`Linker:`): change only `branch=flexray-dev` and the `github=` URL, keep the receipt + vendor
checks, and remove the gitlab mirror loop. The launcher rejects a branch whose committed
`prebuilt.json` is stale, so rebuild artifacts before relying on the installer. After modifying the
installer file, test it on dusk under `qemu-aarch64` + `bwrap` with an isolated `/data` and confirm
the cloned checkout passes `tools/ci/check_prebuilt_receipt.py` and `tools/vendor/check.py`.
