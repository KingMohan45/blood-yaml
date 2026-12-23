from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

from setuptools import Extension, setup
from setuptools.command.build_ext import build_ext

ROOT = Path(__file__).resolve().parent
BUILD_DIR = ROOT / "build"
INCLUDE_DIR = ROOT / "include"
STATICLIB = BUILD_DIR / "libblood_yaml_core.a"
HEADER = INCLUDE_DIR / "blood_yaml_core.h"

if sys.platform == "darwin" and platform.machine() == "arm64":
    if not os.environ.get("MACOSX_DEPLOYMENT_TARGET"):
        os.environ["MACOSX_DEPLOYMENT_TARGET"] = "15.0"


def find_blood_bin() -> str:
    env_bin = os.environ.get("BLOOD_BIN")
    if env_bin:
        return env_bin
    which_bin = shutil.which("blood")
    if which_bin:
        return which_bin
    default_bin = Path.home() / ".blood" / "bin" / "blood"
    if default_bin.is_file():
        return str(default_bin)
    raise RuntimeError(
        "Could not find the `blood` compiler binary. "
        "Set BLOOD_BIN or install Blood into ~/.blood/bin."
    )


def build_blood_staticlib() -> None:
    blood = find_blood_bin()
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    INCLUDE_DIR.mkdir(parents=True, exist_ok=True)

    env = os.environ.copy()
    if os.environ.get("BLOOD_CPU"):
        env["BLOOD_CPU"] = os.environ["BLOOD_CPU"]
    else:
        env.pop("BLOOD_CPU", None)

    if (ROOT / "package.lock").is_file():
        subprocess.run([blood, "pkg", "fetch"], cwd=ROOT, env=env, check=True)
    subprocess.run([blood, "load", "."], cwd=ROOT, env=env, check=True)
    lto = os.environ.get("BLOOD_LTO") or ("thin" if sys.platform == "darwin" else "off")
    subprocess.run(
        [
            blood,
            "build",
            "blood_yaml",
            "--release",
            f"--lto={lto}",
            "--emit",
            "staticlib",
            "--emit-header",
            str(HEADER.relative_to(ROOT)),
            "-o",
            str(STATICLIB.relative_to(ROOT)),
        ],
        cwd=ROOT,
        env=env,
        check=True,
    )


class BloodBuildExt(build_ext):
    def build_extensions(self) -> None:
        build_blood_staticlib()
        super().build_extensions()


extra_link_args: list[str] = []
libraries: list[str] = []

if sys.platform == "darwin":
    extra_link_args.extend(["-undefined", "dynamic_lookup"])
elif sys.platform.startswith("linux"):
    libraries.extend(["m", "pthread"])

ext_modules = [
    Extension(
        name="blood_yaml._blood_yaml",
        sources=["csrc/blood_yaml_py.c"],
        include_dirs=[str(INCLUDE_DIR)],
        extra_compile_args=["-O3", "-fPIC"],
        extra_objects=[str(STATICLIB)],
        extra_link_args=extra_link_args,
        libraries=libraries,
    )
]

setup(
    ext_modules=ext_modules,
    cmdclass={"build_ext": BloodBuildExt},
)
