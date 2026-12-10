#!/usr/bin/env python3
"""Resolve a MacSteamLauncher profile into a clean Wine launch environment."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys


BACKENDS = ("d3dmetal", "dxmt", "dxvk3")
BASE_ENV_KEYS = (
    "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "TMPDIR", "TERM", "SHELL",
    "SSH_AUTH_SOCK", "XPC_FLAGS", "XPC_SERVICE_NAME", "__CF_USER_TEXT_ENCODING",
    "DISPLAY",
)
CAP_ENV_KEYS = ("DXVK_CONFIG", "DXVK_FRAME_RATE", "DXMT_CONFIG", "D3DM_MAX_FPS",
                "D3DM_SUPPORT_DXR", "D3DM_ENABLE_METALFX")


def absolute_path(value: str | Path) -> str:
    return str(Path(value).expanduser().resolve())


def nonnegative_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be an integer") from exc
    if parsed < 0:
        raise argparse.ArgumentTypeError("must be zero or a positive integer")
    return parsed


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--list-profiles", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--print-env", action="store_true")
    p.add_argument("--emit-spec-json", action="store_true")
    p.add_argument("--emit-spec-nul", action="store_true")
    p.add_argument("--profiles", help="Path to profiles.json")
    p.add_argument("--profile", dest="profile_option")
    p.add_argument("--backend", choices=BACKENDS)
    p.add_argument("--max-fps", type=nonnegative_int, metavar="INT")
    p.add_argument("--engine-contents", help="Path to engine Contents")
    p.add_argument("--prefix", help="Use this Wine prefix")
    p.add_argument("--shared-prefix", action="store_true")
    p.add_argument("--debug", default="-all", help="Value for WINEDEBUG")
    p.add_argument("--hud", action="store_true")
    p.add_argument("--rosetta-avx", action="store_true")
    p.add_argument("--no-dxr", action="store_true",
                   help="Disable D3DMetal DXR raytracing exposure (on by default on M3+ Macs)")
    p.add_argument("--metalfx", action="store_true", help="Enable MetalFX for D3DMetal")
    p.add_argument("--dxvk-async", action="store_true")
    p.add_argument("--mvk-fast-math", action="store_true")
    p.add_argument("--vk-legacy-icd", action="store_true")
    return p


def load_profiles(path_arg: str | None) -> dict:
    if path_arg:
        candidates = [Path(path_arg).expanduser()]
    else:
        here = Path(__file__).resolve().parent
        candidates = [here.parent / "profiles.json", here / "profiles.json"]
    data = None
    source = None
    for path in candidates:
        if path.is_file():
            with path.open(encoding="utf-8") as f:
                data = json.load(f)
            source = path
            break
    if data is None:
        raise FileNotFoundError("Could not find profiles.json; pass --profiles <path>")
    if not isinstance(data, dict) or not isinstance(data.get("profiles"), dict):
        raise ValueError(f"Invalid profiles file (expected a 'profiles' object): {source}")

    profiles = dict(data["profiles"])
    override_path = Path.home() / ".config/mac-steam-launcher/profiles.json"
    if override_path.is_file():
        with override_path.open(encoding="utf-8") as f:
            override = json.load(f)
        if not isinstance(override, dict) or not isinstance(override.get("profiles"), dict):
            raise ValueError(f"Invalid profiles file (expected a 'profiles' object): {override_path}")
        profiles.update(override["profiles"])
    return profiles


def engine_contents(args: argparse.Namespace) -> Path:
    explicit = args.engine_contents or os.environ.get("MAC_STEAM_LAUNCHER_ENGINE_CONTENTS")
    if explicit:
        return Path(explicit).expanduser().resolve()
    home = Path.home()
    migrated = home / "Library/Application Support/MacSteamLauncher/engine/Contents"
    if migrated.exists():
        return migrated.resolve()
    return (home / "Applications/Sikarugir/Steam.app/Contents").resolve()


def resolve(args: argparse.Namespace, profiles: dict) -> dict:
    try:
        profile = profiles[args.profile]
    except KeyError as exc:
        names = ", ".join(sorted(profiles))
        raise ValueError(f"Unknown profile {args.profile!r}. Available profiles: {names}") from exc

    backend = args.backend or profile["backend"]
    if backend not in BACKENDS:
        raise ValueError(f"Unsupported backend in profile {args.profile!r}: {backend!r}")

    max_fps = args.max_fps
    if max_fps is None:
        max_fps = profile.get("default_max_fps", 0)

    contents = engine_contents(args)
    wine_root = contents / "SharedSupport" / "wine"
    lib = wine_root / "lib" / "wine"
    renderer = contents / "SharedSupport" / "renderer"
    frameworks = contents / "Frameworks"
    gst_lib = frameworks / "GStreamer.framework" / "Versions" / "Current" / "lib"
    icd = contents / "Resources" / "vulkan" / "icd.d" / "MoltenVK_icd.json"
    prefix = (Path(args.prefix).expanduser() if args.prefix else
              contents / "SharedSupport" / "prefix" if args.shared_prefix else
              Path.home() / "Library/Application Support/MacSteamLauncher/prefix")
    prefix_s = absolute_path(prefix)
    wine = absolute_path(wine_root / "bin" / "wine")
    wineserver = absolute_path(wine_root / "bin" / "wineserver")

    env = {key: os.environ[key] for key in BASE_ENV_KEYS
           if key in os.environ and key not in CAP_ENV_KEYS}
    env.update({
        "WINEPREFIX": prefix_s,
        "WINESERVER": wineserver,
        "PATH": f"{wine_root}/bin:/usr/bin:/bin:/usr/sbin:/sbin",
        "WINEDLLPATH": ":".join(str(lib / part) for part in
                                  ("x86_64-windows", "i386-windows", "x86_64-unix")),
        "DYLD_FALLBACK_LIBRARY_PATH": f"{wine_root}/lib:{frameworks}:{gst_lib}:/usr/lib",
        "GST_PLUGIN_PATH": str(gst_lib / "gstreamer-1.0"),
        "SikarugirAppWine11": "1",
        "WINEMSYNC": "1",
        "WINEDEBUG": args.debug,
    })

    if backend == "d3dmetal":
        # ntdll.so excludes steamwebhelper.exe from D3DMetal and uses DXMT for Steam UI compositing.
        env.update({
            "WINEDLLPATH_D3DMETAL": str(renderer / "d3dmetal" / "wine"),
            "CX_APPLEGPTK_LIBD3DSHARED_PATH": str(renderer / "d3dmetal" / "external" / "libd3dshared.dylib"),
            "D3DMETAL_FRAMEWORK_PATH": str(renderer / "d3dmetal" / "external" / "D3DMetal.framework" / "D3DMetal"),
            "WINEDLLPATH_DXMT": str(renderer / "dxmt" / "wine"),
            "DXMT_ALLOW_CROSS_PROCESS_SWAPCHAIN": "1",
        })
        if args.no_dxr or profile.get("no_dxr", False):
            env["D3DM_SUPPORT_DXR"] = "0"
        if args.metalfx or profile.get("metalfx", False):
            env["D3DM_ENABLE_METALFX"] = "1"
    elif backend == "dxmt":
        env.update({
            "WINEDLLPATH_DXMT": str(renderer / "dxmt" / "wine"),
            "DXMT_ALLOW_CROSS_PROCESS_SWAPCHAIN": "1",
        })
    else:
        env.update({
            "WINEDLLPATH_DXVK": str(renderer / "dxvk3" / "wine"),
            "VK_DRIVER_FILES": str(icd),
            "DXVK_SHADER_CACHE_PATH": absolute_path(
                Path.home() / "Library/Application Support/MacSteamLauncher/cache/dxvk3" / args.profile
            ),
        })
        if args.dxvk_async:
            env["DXVK_ASYNC"] = "1"
        if args.mvk_fast_math:
            env["MVK_CONFIG_FAST_MATH_ENABLED"] = "1"
        if args.vk_legacy_icd:
            env["VK_ICD_FILENAMES"] = str(icd)

    if max_fps > 0:
        if backend == "dxmt":
            dxmt_exe = profile.get("dxmt_exe")
            setting = f"d3d11.preferredMaxFrameRate={max_fps}"
            env["DXMT_CONFIG"] = f"[{dxmt_exe}];{setting}" if dxmt_exe else setting
        elif backend == "d3dmetal":
            env["D3DM_MAX_FPS"] = str(max_fps)
        else:
            env["DXVK_CONFIG"] = f"dxvk.maxFrameRate = {max_fps}"

    if args.hud:
        env["MTL_HUD_ENABLED"] = "1"
    if args.rosetta_avx or profile.get("rosetta_avx", False):
        env["ROSETTA_ADVERTISE_AVX"] = "1"

    child = os.environ.get("MAC_STEAM_LAUNCHER_FAKE_CHILD")
    executable = child if child else wine
    if child:
        wineserver = ""
        env["WINESERVER"] = ""
    extra = args.args[1:] if args.args[:1] == ["--"] else args.args
    app_args = profile.get("steam_args", [])
    argv = [executable, r"C:\Program Files (x86)\Steam\Steam.exe", *app_args, *extra]
    lock_dir = Path.home() / "Library/Application Support/MacSteamLauncher/locks"
    lock_name = hashlib.sha256(prefix_s.encode("utf-8")).hexdigest()[:12] + ".lock"
    lock_file = absolute_path(lock_dir / lock_name)
    log_file = absolute_path(Path.home() / "Library/Application Support/MacSteamLauncher/logs/last-session.log")
    return {
        "profile": args.profile,
        "backend": backend,
        "executable": executable,
        "wineserver": wineserver,
        "prefix": prefix_s,
        "lock_file": lock_file,
        "log_file": log_file,
        "argv": argv,
        "env": env,
    }


def emit_json(spec: dict) -> None:
    print(json.dumps(spec, ensure_ascii=False, sort_keys=True))


def emit_nul(spec: dict) -> None:
    records = ["EXEC", spec["executable"], "WINESERVER", spec["wineserver"],
               "LOCK", spec["lock_file"], "LOG", spec["log_file"]]
    for value in spec["argv"]:
        records.extend(("ARG", value))
    for key, value in sorted(spec["env"].items()):
        records.extend(("ENV", f"{key}={value}"))
    records.append("END")
    sys.stdout.buffer.write("\0".join(records).encode("utf-8") + b"\0")


def print_dry_run(spec: dict) -> None:
    print(f"profile: {spec['profile']}")
    print(f"backend: {spec['backend']}")
    print(f"prefix: {spec['prefix']}")
    print(f"executable: {spec['executable']}")
    print("argv: " + json.dumps(spec["argv"], ensure_ascii=False))
    for key in ("WINEPREFIX", "WINESERVER", "WINEDLLPATH", "DYLD_FALLBACK_LIBRARY_PATH",
                "GST_PLUGIN_PATH", "WINEDEBUG", "DXVK_SHADER_CACHE_PATH"):
        if key in spec["env"]:
            print(f"{key}={spec['env'][key]}")


def main() -> int:
    raw_args = sys.argv[1:]
    if "--" in raw_args:
        separator = raw_args.index("--")
        option_args, game_args = raw_args[:separator], raw_args[separator + 1:]
    else:
        option_args, game_args = raw_args, []
    args, unknown = parser().parse_known_args(option_args)
    try:
        profiles = load_profiles(args.profiles)
        positional_profiles = [value for value in unknown if value in profiles]
        if len(positional_profiles) > 1:
            parser().error("only one positional profile may be specified")
        positional_profile = positional_profiles[0] if positional_profiles else None
        unknown = list(unknown)
        if positional_profile is not None:
            unknown.remove(positional_profile)
        if any(value.startswith("-") for value in unknown):
            parser().error("unrecognized arguments: " + " ".join(
                value for value in unknown if value.startswith("-")
            ))
        args.args = unknown + game_args
        args.profile = (args.profile_option or positional_profile or
                        os.environ.get("MAC_STEAM_LAUNCHER_PROFILE", "steam"))
        if args.list_profiles:
            for name in sorted(profiles):
                item = profiles[name]
                print(f"{name:14} {item['backend']:9} {item.get('description', '')}")
            return 0
        spec = resolve(args, profiles)
        fake_child = os.environ.get("MAC_STEAM_LAUNCHER_FAKE_CHILD")
        if not fake_child and (args.emit_spec_nul or not (
                args.dry_run or args.print_env or args.emit_spec_json)):

            prefix = Path(spec["prefix"])
            steam_exe = prefix / "drive_c" / "Program Files (x86)" / "Steam" / "Steam.exe"
            if not prefix.is_dir() or not steam_exe.is_file():
                raise ValueError(
                    f"Steam prefix is missing or incomplete: {prefix}. "
                    "Run scripts/prepare-prefix to create and install Steam."
                )
        if args.print_env:
            for key, value in sorted(spec["env"].items()):
                print(f"{key}={value}")
            return 0
        if args.emit_spec_json:
            if spec["backend"] == "dxvk3" and not args.dry_run:
                Path(spec["env"]["DXVK_SHADER_CACHE_PATH"]).mkdir(parents=True, exist_ok=True)
            emit_json(spec)
            return 0
        if args.emit_spec_nul:
            if spec["backend"] == "dxvk3":
                Path(spec["env"]["DXVK_SHADER_CACHE_PATH"]).mkdir(parents=True, exist_ok=True)
            emit_nul(spec)
            return 0
        if args.dry_run:
            print_dry_run(spec)
            return 0

        if spec["backend"] == "dxvk3":
            Path(spec["env"]["DXVK_SHADER_CACHE_PATH"]).mkdir(parents=True, exist_ok=True)
        os.execve(spec["executable"], spec["argv"], spec["env"])
    except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
        print(f"launch.py: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
