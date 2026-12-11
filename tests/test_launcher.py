#!/usr/bin/env python3
"""Integration tests for the compiled MacSteamLauncher app bundle."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import subprocess
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "build/MacSteamLauncher.app"
BINARY = APP / "Contents/MacOS/MacSteamLauncher"
ENGINE_NAME = "Sikarugir Engine With Spaces"
PROFILES = ("steam", "sf6", "party-animals", "outlier")
BACKENDS = ("d3dmetal", "dxmt", "dxvk3")
POISON = {
    "WINEESYNC": "1",
    "WINEDLLPATH_DXMT": "poison",
    "WINEDLLOVERRIDES": "dxgi=n,b",
    "VK_ICD_FILENAMES": "poison",
    "D3DMETALPATH": "poison",
}
BACKEND_KEYS = {
    "d3dmetal": {
        "WINEDLLPATH_D3DMETAL",
        "CX_APPLEGPTK_LIBD3DSHARED_PATH", "D3DMETAL_FRAMEWORK_PATH",
        "WINEDLLPATH_DXMT", "DXMT_ALLOW_CROSS_PROCESS_SWAPCHAIN",
    },
    "dxmt": {"WINEDLLPATH_DXMT", "DXMT_ALLOW_CROSS_PROCESS_SWAPCHAIN"},
    "dxvk3": {"WINEDLLPATH_DXVK", "VK_DRIVER_FILES", "DXVK_SHADER_CACHE_PATH"},
}


def run(command, *, env=None, timeout=30):
    return subprocess.run(command, cwd=ROOT, env=env, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=timeout, check=False)


def make_executable(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)
    return path


def make_engine(contents: Path, *, fake_wine: str | None = None,
                fake_wineserver: str | None = None) -> None:
    shared = contents / "SharedSupport"
    directories = [
        shared / "wine/lib/wine/x86_64-windows",
        shared / "wine/lib/wine/i386-windows",
        shared / "wine/lib/wine/x86_64-unix",
        shared / "renderer/d3dmetal/wine",
        shared / "renderer/dxmt/wine/x86_64-windows",
        shared / "renderer/dxmt/wine/i386-windows",
        contents / "Frameworks/GStreamer.framework/Versions/Current/lib/gstreamer-1.0",
        contents / "Frameworks/GStreamer.framework/Versions/Current/lib",
        shared / "renderer/dxvk3/wine/x86_64-windows",
        shared / "renderer/dxvk3/wine/i386-windows",
    ]
    files = [
        shared / "renderer/d3dmetal/external/libd3dshared.dylib",
        shared / "renderer/d3dmetal/external/D3DMetal.framework/D3DMetal",
        shared / "renderer/dxmt/wine/x86_64-unix/winemetal.so",
        contents / "Resources/vulkan/icd.d/MoltenVK_icd.json",
        contents / "Resources/vulkan/icd.d/libMoltenVK.dylib",
    ]
    for path in directories:
        path.mkdir(parents=True, exist_ok=True)
    for path in files:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    wine = shared / "wine/bin/wine"
    wineserver = shared / "wine/bin/wineserver"
    if fake_wine is not None:
        make_executable(wine, fake_wine)
    else:
        make_executable(wine, "#!/bin/sh\nexit 0\n")
    if fake_wineserver is not None:
        make_executable(wineserver, fake_wineserver)
    else:
        make_executable(wineserver, "#!/bin/sh\nexit 0\n")
    manifest = contents / "Resources/vulkan/icd.d/MoltenVK_icd.json"
    manifest.write_text(json.dumps({"ICD": {"library_path": "libMoltenVK.dylib"}}), encoding="utf-8")


def base_env(home: Path, contents: Path) -> dict[str, str]:
    env = os.environ.copy()
    env.update({
        "HOME": str(home),
        "MAC_STEAM_LAUNCHER_PYTHON": sys.executable,
        "MAC_STEAM_LAUNCHER_ENGINE_CONTENTS": str(contents),
    })
    env.pop("MAC_STEAM_LAUNCHER_ROOT", None)
    env.pop("MAC_STEAM_LAUNCHER_SKIP_WINESERVER_WAIT", None)
    return env


def make_steam_install(prefix: Path) -> None:
    steam = prefix / "drive_c/Program Files (x86)/Steam/Steam.exe"
    steam.parent.mkdir(parents=True, exist_ok=True)
    steam.touch()


def recorder_script(output: Path, *, delay: float = 0) -> str:
    return f"#!{sys.executable}\n" + (
        "import json, os, sys, time\n"
        f"with open({str(output)!r}, 'w', encoding='utf-8') as f:\n"
        "    json.dump({'argv': sys.argv, 'env': dict(os.environ)}, f, sort_keys=True)\n"
        f"time.sleep({delay!r})\n"
    )


class LauncherIntegrationTests(unittest.TestCase):
    def test_1_built_bundle_is_valid_arm64_and_signed(self):
        self.assertTrue(BINARY.is_file(), f"missing compiled launcher: {BINARY}")
        plist = run(["plutil", "-lint", str(APP / "Contents/Info.plist")])
        self.assertEqual(plist.returncode, 0, plist.stdout + plist.stderr)
        image = run(["file", str(BINARY)])
        self.assertEqual(image.returncode, 0, image.stdout + image.stderr)
        self.assertIn("Mach-O", image.stdout)
        self.assertIn("arm64", image.stdout)
        signed = run(["codesign", "--verify", "--strict", "--verbose=2", str(APP)])
        self.assertEqual(signed.returncode, 0, signed.stdout + signed.stderr)

    def test_bundle_icon_is_installed_and_declared(self):
        icon = APP / "Contents/Resources/AppIcon.icns"
        self.assertTrue(icon.is_file(), f"missing app icon: {icon}")
        import plistlib
        with (APP / "Contents/Info.plist").open("rb") as f:
            metadata = plistlib.load(f)
        self.assertEqual(metadata.get("CFBundleIconFile"), "AppIcon")

    def test_engine_autodetection_prefers_migrated_location(self):
        with tempfile.TemporaryDirectory(prefix="mac-steam-launcher home ") as raw:
            home = Path(raw)
            migrated = home / "Library/Application Support/MacSteamLauncher/engine/Contents"
            legacy = home / "Applications/Sikarugir/Steam.app/Contents"
            migrated.mkdir(parents=True)
            legacy.mkdir(parents=True)
            env = os.environ.copy()
            env["HOME"] = str(home)
            env["MAC_STEAM_LAUNCHER_PYTHON"] = sys.executable
            env.pop("MAC_STEAM_LAUNCHER_ENGINE_CONTENTS", None)
            result = run([sys.executable, str(ROOT / "launcher/launch.py"),
                          "--emit-spec-json"], env=env)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            spec = json.loads(result.stdout)
            self.assertEqual(spec["executable"], str((migrated / "SharedSupport/wine/bin/wine").resolve()))

    def test_user_profile_override_merges_with_bundled_profiles(self):
        with tempfile.TemporaryDirectory(prefix="mac-steam-launcher profiles ") as raw:
            home = Path(raw)
            override = home / ".config/mac-steam-launcher/profiles.json"
            override.parent.mkdir(parents=True)
            override.write_text(json.dumps({"profiles": {
                "custom-game": {"backend": "dxmt", "steam_args": ["-silent", "-applaunch", "42"],
                                "description": "Custom game"}
            }}), encoding="utf-8")
            env = os.environ.copy()
            env["HOME"] = str(home)
            result = run([sys.executable, str(ROOT / "launcher/launch.py"),
                          "--emit-spec-json", "--profile", "custom-game"], env=env)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            spec = json.loads(result.stdout)
            self.assertEqual(spec["profile"], "custom-game")
            self.assertEqual(spec["backend"], "dxmt")
            self.assertEqual(spec["argv"][2:], ["-silent", "-applaunch", "42"])

    def test_2_all_profiles_and_backends_preserve_exact_launch_contract(self):
        with tempfile.TemporaryDirectory(prefix="mac-steam-launcher test ") as raw:
            temp = Path(raw)
            home = temp / "Home With Spaces"
            contents = temp / ENGINE_NAME / "Contents"
            home.mkdir()
            make_engine(contents)
            for profile in PROFILES:
                for backend in BACKENDS:
                    with self.subTest(profile=profile, backend=backend):
                        prefix = home / "Library" / "Application Support" / "MacSteamLauncher" / "prefix" / "Program Files (x86)" / profile
                        output = temp / f"record-{profile}-{backend}.json"
                        child = make_executable(
                            temp / f"fake-child-{profile}-{backend}", recorder_script(output)
                        )
                        env = base_env(home, contents)
                        env.update(POISON)
                        env["MAC_STEAM_LAUNCHER_FAKE_CHILD"] = str(child)
                        env["MAC_STEAM_LAUNCHER_PROFILE"] = profile
                        result = run([str(BINARY), "--backend", backend, "--prefix", str(prefix)], env=env)
                        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                        self.assertTrue(output.is_file(), f"fake child did not record invocation: {output}")
                        record = json.loads(output.read_text(encoding="utf-8"))
                        child_env = record["env"]
                        self.assertEqual(record["argv"][0], str(child))
                        self.assertEqual(record["argv"][1], r"C:\Program Files (x86)\Steam\Steam.exe")
                        expected_app_args = {
                            "steam": [],
                            "sf6": ["-silent", "-applaunch", "1364780"],
                            "party-animals": ["-silent", "-applaunch", "1260320"],
                            "outlier": ["-silent", "-applaunch", "5207980"],
                        }[profile]
                        self.assertEqual(record["argv"][2:], expected_app_args)
                        self.assertEqual(child_env["SikarugirAppWine11"], "1")
                        self.assertEqual(child_env["WINEMSYNC"], "1")
                        self.assertEqual(child_env["WINEDEBUG"], "-all")
                        self.assertEqual(child_env["WINEPREFIX"], str(prefix.resolve()))
                        self.assertEqual(child_env["DYLD_FALLBACK_LIBRARY_PATH"],
                                         f"{contents.resolve()}/SharedSupport/wine/lib:"
                                         f"{contents.resolve()}/Frameworks:"
                                         f"{contents.resolve()}/Frameworks/GStreamer.framework/Versions/Current/lib:/usr/lib")
                        for key, value in POISON.items():
                            if key in BACKEND_KEYS[backend]:
                                self.assertNotEqual(child_env.get(key), value,
                                                    f"poisoned {key} value leaked to child")
                            else:
                                self.assertNotIn(key, child_env, f"poisoned {key} leaked to child")
                        active = BACKEND_KEYS[backend]
                        if backend == "d3dmetal":
                            expected_d3dmetal = {
                                "WINEDLLPATH_D3DMETAL": contents / "SharedSupport/renderer/d3dmetal/wine",
                                "CX_APPLEGPTK_LIBD3DSHARED_PATH": contents / "SharedSupport/renderer/d3dmetal/external/libd3dshared.dylib",
                                "D3DMETAL_FRAMEWORK_PATH": contents / "SharedSupport/renderer/d3dmetal/external/D3DMetal.framework/D3DMetal",
                                "WINEDLLPATH_DXMT": contents / "SharedSupport/renderer/dxmt/wine",
                            }
                            for key, path in expected_d3dmetal.items():
                                self.assertEqual(child_env[key], str(path.resolve()))
                            self.assertEqual(child_env["DXMT_ALLOW_CROSS_PROCESS_SWAPCHAIN"], "1")
                            self.assertNotIn("WINEDLLPATH_DXVK", child_env)
                            self.assertNotIn("VK_DRIVER_FILES", child_env)
                        for other, keys in BACKEND_KEYS.items():
                            if other != backend:
                                for key in keys - active:
                                    self.assertNotIn(key, child_env, f"{key} leaked from {other}")
                        for key in active:
                            self.assertIn(key, child_env)
                            if key not in {"DXMT_ALLOW_CROSS_PROCESS_SWAPCHAIN"}:
                                self.assertTrue(Path(child_env[key]).exists(),
                                                f"{key} path does not exist: {child_env[key]}")
                        self.assertEqual(child_env.get("DXMT_ALLOW_CROSS_PROCESS_SWAPCHAIN"),
                                         "1" if backend in {"d3dmetal", "dxmt"} else None)
                        self.assertIn("Application Support", child_env["WINEPREFIX"])
                        self.assertIn("Program Files (x86)", child_env["WINEPREFIX"])
                        if backend == "dxvk3":
                            self.assertEqual(child_env["VK_DRIVER_FILES"], str((contents / "Resources/vulkan/icd.d/MoltenVK_icd.json").resolve()))

    def test_15_max_fps_caps_are_backend_specific_and_parent_caps_are_scrubbed(self):
        with tempfile.TemporaryDirectory(prefix="mac-steam-launcher max fps ") as raw:
            temp = Path(raw)
            home, contents = temp / "home", temp / ENGINE_NAME / "Contents"
            home.mkdir()
            make_engine(contents)
            cases = [
                ("party-animals", None, ["--max-fps", "60"],
                 {"DXMT_CONFIG": "[PartyAnimals.exe];d3d11.preferredMaxFrameRate=60"},
                 {"D3DM_MAX_FPS", "DXVK_CONFIG", "DXVK_FRAME_RATE"}),
                ("sf6", None, ["--max-fps", "60"],
                 {"D3DM_MAX_FPS": "60"}, {"DXMT_CONFIG", "DXVK_CONFIG", "DXVK_FRAME_RATE"}),
                ("party-animals", "dxvk3", ["--max-fps", "60"],
                 {"DXVK_CONFIG": "dxvk.maxFrameRate = 60"}, {"DXMT_CONFIG", "D3DM_MAX_FPS", "DXVK_FRAME_RATE"}),
                ("sf6", None, [], {},
                 {"DXMT_CONFIG", "D3DM_MAX_FPS", "DXVK_CONFIG", "DXVK_FRAME_RATE"}),
            ]
            stale_caps = {
                "DXMT_CONFIG": "bad",
                "D3DM_MAX_FPS": "999",
                "DXVK_CONFIG": "stale config",
                "DXVK_FRAME_RATE": "999",
            }
            for index, (profile, backend, fps_args, expected, absent) in enumerate(cases):
                with self.subTest(profile=profile, backend=backend, fps_args=fps_args):
                    output = temp / f"max-fps-{index}.json"
                    child = make_executable(
                        temp / f"fake-child-{index}", recorder_script(output)
                    )
                    env = base_env(home, contents)
                    env.update(stale_caps)
                    env["MAC_STEAM_LAUNCHER_FAKE_CHILD"] = str(child)
                    env.pop("MAC_STEAM_LAUNCHER_PROFILE", None)
                    command = [str(BINARY), profile]
                    if backend is not None:
                        command.extend(["--backend", backend])
                    command.extend(fps_args)
                    command.extend(["--prefix", str(temp / f"prefix-{index}")])
                    result = run(command, env=env)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    record = json.loads(output.read_text(encoding="utf-8"))
                    child_env = record["env"]
                    for key, value in expected.items():
                        self.assertEqual(child_env.get(key), value)
                    for key in absent:
                        self.assertNotIn(key, child_env)

    def test_d3dmetal_toggles_and_profile_defaults(self):
        with tempfile.TemporaryDirectory(prefix="mac-steam-launcher d3dmetal options ") as raw:
            temp = Path(raw)
            home, contents = temp / "home", temp / ENGINE_NAME / "Contents"
            home.mkdir()
            make_engine(contents)
            env_base = base_env(home, contents)
            env_base.pop("MAC_STEAM_LAUNCHER_PROFILE", None)
            env_base.update({"D3DM_SUPPORT_DXR": "1", "D3DM_ENABLE_METALFX": "1"})

            for backend in BACKENDS:
                with self.subTest(backend=backend):
                    output = temp / f"{backend}.json"
                    child = make_executable(temp / f"child-{backend}", recorder_script(output))
                    env = dict(env_base, MAC_STEAM_LAUNCHER_FAKE_CHILD=str(child))
                    result = run([str(BINARY), "sf6", "--backend", backend,
                                  "--no-dxr", "--metalfx"], env=env)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    child_env = json.loads(output.read_text(encoding="utf-8"))["env"]
                    if backend == "d3dmetal":
                        self.assertEqual(child_env.get("D3DM_SUPPORT_DXR"), "0")
                        self.assertEqual(child_env.get("D3DM_ENABLE_METALFX"), "1")
                    else:
                        self.assertNotIn("D3DM_SUPPORT_DXR", child_env)
                        self.assertNotIn("D3DM_ENABLE_METALFX", child_env)

            output = temp / "omitted.json"
            child = make_executable(temp / "child-omitted", recorder_script(output))
            env = dict(env_base, MAC_STEAM_LAUNCHER_FAKE_CHILD=str(child))
            result = run([str(BINARY), "sf6"], env=env)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            child_env = json.loads(output.read_text(encoding="utf-8"))["env"]
            self.assertNotIn("D3DM_SUPPORT_DXR", child_env)
            self.assertNotIn("D3DM_ENABLE_METALFX", child_env)

            override_path = home / ".config/mac-steam-launcher/profiles.json"
            override_path.parent.mkdir(parents=True)
            override_path.write_text(json.dumps({"profiles": {
                "profile-options": {
                    "backend": "d3dmetal", "steam_args": [], "no_dxr": True,
                    "default_max_fps": 90, "rosetta_avx": True
                }
            }}), encoding="utf-8")
            output = temp / "profile-options.json"
            child = make_executable(temp / "child-profile-options", recorder_script(output))
            env = dict(env_base, MAC_STEAM_LAUNCHER_FAKE_CHILD=str(child))
            result = run([str(BINARY), "profile-options"], env=env)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            child_env = json.loads(output.read_text(encoding="utf-8"))["env"]
            self.assertEqual(child_env.get("D3DM_SUPPORT_DXR"), "0")
            self.assertEqual(child_env.get("D3DM_MAX_FPS"), "90")
            self.assertEqual(child_env.get("ROSETTA_ADVERTISE_AVX"), "1")
            self.assertNotIn("D3DM_ENABLE_METALFX", child_env)

            output = temp / "profile-options-cli-override.json"
            child = make_executable(temp / "child-profile-options-cli", recorder_script(output))
            env = dict(env_base, MAC_STEAM_LAUNCHER_FAKE_CHILD=str(child))
            result = run([str(BINARY), "profile-options", "--max-fps", "120"], env=env)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            child_env = json.loads(output.read_text(encoding="utf-8"))["env"]
            self.assertEqual(child_env.get("D3DM_MAX_FPS"), "120")

    def test_3_passthrough_accepts_profile_after_options(self):
        with tempfile.TemporaryDirectory(prefix="mac-steam-launcher passthrough ") as raw:
            temp = Path(raw)
            home, contents = temp / "home", temp / ENGINE_NAME / "Contents"
            home.mkdir()
            make_engine(contents)
            env = base_env(home, contents)
            env.pop("MAC_STEAM_LAUNCHER_PROFILE", None)
            result = run([str(BINARY), "sf6", "--dry-run"], env=env)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("profile: sf6", result.stdout)

    def test_4_flags_before_positional_profile_selects_profile(self):
        with tempfile.TemporaryDirectory(prefix="mac-steam-launcher flag order ") as raw:
            temp = Path(raw)
            home, contents = temp / "home", temp / ENGINE_NAME / "Contents"
            home.mkdir()
            make_engine(contents)
            output = temp / "sf6.json"
            child = make_executable(temp / "fake-child", recorder_script(output))
            env = base_env(home, contents)
            env.pop("MAC_STEAM_LAUNCHER_PROFILE", None)
            env["MAC_STEAM_LAUNCHER_FAKE_CHILD"] = str(child)
            result = run([str(BINARY), "--hud", "sf6"], env=env)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            record = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(record["argv"], [
                str(child), r"C:\Program Files (x86)\Steam\Steam.exe",
                "-silent", "-applaunch", "1364780"
            ])
            self.assertEqual(record["env"]["MTL_HUD_ENABLED"], "1")

    def test_5_positional_profile_before_flag_selects_party_animals(self):
        with tempfile.TemporaryDirectory(prefix="mac-steam-launcher positional ") as raw:
            temp = Path(raw)
            home, contents = temp / "home", temp / ENGINE_NAME / "Contents"
            home.mkdir()
            make_engine(contents)
            output = temp / "party.json"
            child = make_executable(temp / "fake-child", recorder_script(output))
            env = base_env(home, contents)
            env.pop("MAC_STEAM_LAUNCHER_PROFILE", None)
            env["MAC_STEAM_LAUNCHER_FAKE_CHILD"] = str(child)
            result = run([str(BINARY), "party-animals", "--hud"], env=env)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            record = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(record["argv"], [
                str(child), r"C:\Program Files (x86)\Steam\Steam.exe",
                "-silent", "-applaunch", "1260320"
            ])
            self.assertEqual(record["env"]["WINEDLLPATH_DXMT"],
                             str((contents / "SharedSupport/renderer/dxmt/wine").resolve()))
            self.assertEqual(record["env"]["MTL_HUD_ENABLED"], "1")

    def test_6_missing_steam_prefix_fails_without_creating_it(self):
        with tempfile.TemporaryDirectory(prefix="mac-steam-launcher missing prefix ") as raw:
            temp = Path(raw)
            home, contents = temp / "home", temp / ENGINE_NAME / "Contents"
            home.mkdir()
            make_engine(contents)
            prefix = temp / "missing prefix"
            env = base_env(home, contents)
            env.pop("MAC_STEAM_LAUNCHER_FAKE_CHILD", None)
            result = run([str(BINARY), "--prefix", str(prefix)], env=env)
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("prepare-prefix", result.stderr)
            self.assertFalse(prefix.exists())
            nul_result = run([str(BINARY), "--emit-spec-nul", "--prefix", str(prefix)], env=env)
            self.assertNotEqual(nul_result.returncode, 0, nul_result.stdout + nul_result.stderr)
            self.assertIn("prepare-prefix", nul_result.stderr)
            self.assertFalse(prefix.exists())

    def test_13_separator_keeps_dry_run_under_native_supervision(self):
        with tempfile.TemporaryDirectory(prefix="mac-steam-launcher separator ") as raw:
            temp = Path(raw)
            home, contents = temp / "home", temp / ENGINE_NAME / "Contents"
            home.mkdir()
            make_engine(contents)
            output = temp / "separator.json"
            child = make_executable(temp / "slow-child", recorder_script(output, delay=1.5))
            env = base_env(home, contents)
            env.pop("MAC_STEAM_LAUNCHER_PROFILE", None)
            env["MAC_STEAM_LAUNCHER_FAKE_CHILD"] = str(child)
            command = [str(BINARY), "sf6", "--", "--dry-run"]
            first = subprocess.Popen(command, cwd=ROOT, env=env, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True)
            deadline = time.monotonic() + 5
            while not output.exists() and first.poll() is None and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(output.is_file(), "fake child did not receive the game arguments")
            second = run(command, env=env)
            self.assertNotEqual(second.returncode, 0, second.stdout + second.stderr)
            self.assertIn("another MacSteamLauncher session is already active", second.stderr)
            stdout, stderr = first.communicate(timeout=8)
            self.assertEqual(first.returncode, 0, stdout + stderr)
            record = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(record["argv"], [
                str(child), r"C:\Program Files (x86)\Steam\Steam.exe",
                "-silent", "-applaunch", "1364780", "--dry-run"
            ])

    def test_14_emit_spec_nul_dry_run_still_validates_prefix(self):
        with tempfile.TemporaryDirectory(prefix="mac-steam-launcher emit nul ") as raw:
            env = os.environ.copy()
            env["HOME"] = raw
            env.pop("MAC_STEAM_LAUNCHER_FAKE_CHILD", None)
            result = run([
                sys.executable, str(ROOT / "launcher/launch.py"),
                "--emit-spec-nul", "--dry-run", "--prefix", "/nonexistent"
            ], env=env)
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("Steam prefix is missing or incomplete", result.stderr)

    def test_9_nonzero_wineserver_wait_status_is_propagated(self):
        with tempfile.TemporaryDirectory(prefix="mac-steam-launcher wineserver failure ") as raw:
            temp = Path(raw)
            home, contents = temp / "home", temp / ENGINE_NAME / "Contents"
            home.mkdir()
            make_engine(contents, fake_wineserver=(
                "#!/bin/sh\n"
                "if [ \"$1\" = \"-w\" ]; then exit 23; fi\n"
                "if [ \"$1\" = \"-k\" ]; then exit 0; fi\n"
                "exit 1\n"
            ))
            env = base_env(home, contents)
            prefix = temp / "prefix"
            make_steam_install(prefix)
            result = run([str(BINARY), "--prefix", str(prefix)], env=env)
            self.assertEqual(result.returncode, 23, result.stdout + result.stderr)

    def test_10_finder_process_serial_argument_is_ignored(self):
        with tempfile.TemporaryDirectory(prefix="mac-steam-launcher finder ") as raw:
            temp = Path(raw)
            home, contents = temp / "home", temp / ENGINE_NAME / "Contents"
            home.mkdir()
            make_engine(contents)
            output = temp / "finder.json"
            child = make_executable(temp / "fake-child", recorder_script(output))
            env = base_env(home, contents)
            env.update({"MAC_STEAM_LAUNCHER_FAKE_CHILD": str(child),
                        "MAC_STEAM_LAUNCHER_PROFILE": "sf6"})
            result = run([str(BINARY), "-psn_0_987654"], env=env)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            record = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(record["argv"], [str(child), r"C:\Program Files (x86)\Steam\Steam.exe", "-silent", "-applaunch", "1364780"])

    def test_11_same_prefix_is_locked_while_first_child_runs(self):
        with tempfile.TemporaryDirectory(prefix="mac-steam-launcher lock ") as raw:
            temp = Path(raw)
            home, contents = temp / "home", temp / ENGINE_NAME / "Contents"
            home.mkdir()
            make_engine(contents)
            child = make_executable(temp / "slow-child", recorder_script(temp / "slow.json", delay=1.5))
            env = base_env(home, contents)
            env["MAC_STEAM_LAUNCHER_FAKE_CHILD"] = str(child)
            prefix = str(temp / "shared prefix" / "Program Files (x86)")
            first = subprocess.Popen([str(BINARY), "--prefix", prefix], cwd=ROOT, env=env,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            deadline = time.monotonic() + 5
            while not (temp / "slow.json").exists() and first.poll() is None and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue((temp / "slow.json").exists(), "first child never started")
            second = run([str(BINARY), "--prefix", prefix], env=env)
            self.assertNotEqual(second.returncode, 0, second.stdout + second.stderr)
            self.assertIn("another MacSteamLauncher session is already active", second.stderr)
            stdout, stderr = first.communicate(timeout=8)
            self.assertEqual(first.returncode, 0, stdout + stderr)

    def test_12_waits_for_fake_wineserver_and_releases_lock(self):
        with tempfile.TemporaryDirectory(prefix="mac-steam-launcher wineserver ") as raw:
            temp = Path(raw)
            home, contents = temp / "home", temp / ENGINE_NAME / "Contents"
            home.mkdir()
            child_record = temp / "wine.json"
            event_record = temp / "launch-order.jsonl"
            server_record = temp / "wineserver.jsonl"
            fake_wine = (
                f"#!{sys.executable}\nimport json, os, sys\n"
                f"with open({str(event_record)!r}, 'a', encoding='utf-8') as f:\n"
                "    f.write(json.dumps('EXEC') + '\\n')\n"
                f"with open({str(child_record)!r}, 'w', encoding='utf-8') as f:\n"
                "    json.dump({'argv': sys.argv, 'env': dict(os.environ)}, f)\n"
            )
            fake_server = (
                f"#!{sys.executable}\nimport json, sys, time\n"
                f"with open({str(server_record)!r}, 'a', encoding='utf-8') as f:\n"
                "    f.write(json.dumps(sys.argv) + '\\n')\n"
                "    f.flush()\n"
                f"with open({str(event_record)!r}, 'a', encoding='utf-8') as f:\n"
                "    f.write(json.dumps(sys.argv[-1]) + '\\n')\n"
                "if sys.argv[-1] == '-w': time.sleep(0.65)\n"
            )
            make_engine(contents, fake_wine=fake_wine, fake_wineserver=fake_server)
            env = base_env(home, contents)
            prefix = temp / "wait prefix"
            make_steam_install(prefix)
            started = time.monotonic()
            first = subprocess.Popen([str(BINARY), "--prefix", str(prefix)], cwd=ROOT, env=env,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            deadline = time.monotonic() + 8
            while (not server_record.exists() or len(server_record.read_text().splitlines()) < 2) and \
                    first.poll() is None and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(child_record.is_file())
            self.assertTrue(server_record.is_file())
            invocations = [json.loads(line) for line in server_record.read_text().splitlines()]
            server_path = str((contents / "SharedSupport/wine/bin/wineserver").resolve())
            self.assertEqual(invocations[:2], [[server_path, "-k"], [server_path, "-w"]])
            self.assertEqual([json.loads(line) for line in event_record.read_text().splitlines()],
                             ["-k", "EXEC", "-w"])
            second = run([str(BINARY), "--prefix", str(prefix)], env=env, timeout=8)
            self.assertNotEqual(second.returncode, 0, second.stdout + second.stderr)
            self.assertIn("another MacSteamLauncher session is already active", second.stderr)
            stdout, stderr = first.communicate(timeout=8)
            elapsed = time.monotonic() - started
            self.assertEqual(first.returncode, 0, stdout + stderr)
            self.assertGreaterEqual(elapsed, 0.6, f"launcher returned before wineserver -w finished ({elapsed:.3f}s)")
            invocations = [json.loads(line) for line in server_record.read_text().splitlines()]
            self.assertEqual(invocations, [[server_path, "-k"], [server_path, "-w"], [server_path, "-k"]])
            self.assertEqual([json.loads(line) for line in event_record.read_text().splitlines()],
                             ["-k", "EXEC", "-w", "-k"])
            second = run([str(BINARY), "--prefix", str(prefix)], env=env, timeout=8)
            self.assertEqual(second.returncode, 0, second.stdout + second.stderr)

    def test_6_doctor_passes_built_bundle_and_engine_renderer_checks(self):
        env = os.environ.copy()
        env["HOME"] = str(Path.home())
        result = run(["./scripts/doctor"], env=env, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("PASS Built app Info.plist", result.stdout)
        self.assertIn("PASS Built app codesign verification", result.stdout)
        self.assertIn("all required engine/renderer checks passed", result.stdout)
        for label in ("Engine wine", "Engine wineserver", "Engine ntdll.so",
                      "D3DMetal renderer wine", "D3DMetal libd3dshared.dylib",
                      "D3DMetal framework binary", "DXMT x86_64-windows",
                      "DXMT i386-windows", "DXMT winemetal.so", "DXVK3 x86_64-windows",
                      "DXVK3 i386-windows", "MoltenVK ICD library"):
            self.assertRegex(result.stdout, rf"(?m)^PASS {label}(?:\s|$)")


if __name__ == "__main__":
    unittest.main(verbosity=2)
