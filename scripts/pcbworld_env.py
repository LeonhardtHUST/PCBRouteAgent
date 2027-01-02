"""Print the Conda environment name for a PCBWorld checkout; never run its installer."""
import os
import re
import sys
from pathlib import Path


def environment_name(root, platform, profile=None, override=None):
    if not (root / "tools/setup/setup_all.sh").is_file():
        raise ValueError(f"PCBWorld installer not found under {root}")
    manifests = {"linux": "environment.yml", "darwin": "environment.macos.yml"}
    if platform not in manifests:
        raise ValueError("PCBWorld setup supports Linux x86_64 and macOS arm64")
    manifest = root / manifests[platform]
    # Both supported installers ship an unquoted top-level name. Do not parse arbitrary
    # YAML or guess from installed environments; this runs before Python dependencies exist.
    names = [s.partition(":")[2].partition("#")[0].strip()
             for s in manifest.read_text(encoding="utf-8").splitlines() if re.match(r"^name\s*:", s)]
    if names not in (["pcbworld-core"], ["pcbworld"]):
        raise ValueError(f"{manifest}: missing, ambiguous or unsupported environment name")
    if names == ["pcbworld"]:
        if profile and profile != "full":
            raise ValueError("this PCBWorld checkout has no split profiles; unset PCBWORLD_PROFILE or use full")
        default = "pcbworld"
    else:
        profile = profile or "core"
        if profile not in {"core", "dev", "figures", "baselines", "rl", "hosted", "gpu", "full"}:
            raise ValueError(f"unknown PCBWORLD_PROFILE: {profile}")
        if platform == "darwin" and profile == "gpu":
            raise ValueError("the gpu profile requires Linux x86_64")
        default = "pcbworld" if profile == "full" else f"pcbworld-{profile}"
    return override or default


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: python3 scripts/pcbworld_env.py PCBWORLD_ROOT")
    try:
        print(environment_name(Path(sys.argv[1]), sys.platform,
                               os.environ.get("PCBWORLD_PROFILE"), os.environ.get("PCBWORLD_ENV")))
    except (OSError, ValueError) as exc:
        sys.exit(str(exc))
