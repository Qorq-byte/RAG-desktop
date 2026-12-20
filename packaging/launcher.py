"""Frozen GUI/CLI dispatch; child reader mode must not initialize user storage."""

import multiprocessing
import json
import os
from pathlib import Path
import sys
import tomllib


# Supabase publishable keys identify a client; they grant no service-role privileges.
# Never place SMTP credentials or a secret/service-role key in the installer.
PUBLIC_AUTH_URL = "https://hzzsuckwnpvknrmynghm.supabase.co"
PUBLIC_AUTH_KEY = "sb_publishable_tP2U5C-gcJlJ3u0cYGs-Vw_YH5i_aGi"


def apply_public_auth_defaults(config: Path) -> None:
    """Keep older installs with empty auth fields usable without changing their file."""

    auth_keys = {"RAGDB_AUTH", "RAGDB_AUTH__URL", "RAGDB_AUTH__PUBLISHABLE_KEY"}
    if any(name.upper() in auth_keys for name in os.environ):
        return
    try:
        with config.open("rb") as stream:
            values = tomllib.load(stream)
    except (OSError, tomllib.TOMLDecodeError):
        return
    auth = values.get("auth") or {}
    if not isinstance(auth, dict) or auth.get("url") or auth.get("publishable_key"):
        return
    from dotenv import dotenv_values

    if any(name.upper() in auth_keys for name in dotenv_values(Path(".env"))):
        return
    os.environ["RAGDB_AUTH__URL"] = PUBLIC_AUTH_URL
    os.environ["RAGDB_AUTH__PUBLISHABLE_KEY"] = PUBLIC_AUTH_KEY


def default_config() -> Path:
    location = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "RAGDB"
    location.mkdir(parents=True, exist_ok=True)
    config = location / "config.toml"
    if not config.exists():
        try:
            with config.open("x", encoding="utf-8") as stream:
                stream.write('[auth]\nurl = ' + json.dumps(PUBLIC_AUTH_URL) +
                             '\npublishable_key = ' + json.dumps(PUBLIC_AUTH_KEY) +
                             '\n\n[storage]\ndata_dir = ' + json.dumps(str(location / ".data")) +
                             '\n\n[embedding]\nprovider = "ollama"\nollama_model = "embeddinggemma:latest"\n\n[chat]\nprovider = "local"\n')
        except FileExistsError:
            pass
    return config


def main():
    multiprocessing.freeze_support()
    if sys.argv[1:2] == ["--index-reader"]:
        from ragdb.infrastructure.vectorstore.query import reader_main
        reader_main()
        return 0
    if sys.argv[1:2] == ["--self-test"]:
        from ragdb.packaging_check import run
        return run()
    # Resolve relative paths in the caller's directory. An explicit library
    # should not also create or change the default installation profile.
    config = None
    for index, argument in enumerate(sys.argv[1:], 1):
        if argument == "--":
            break
        if argument != "--config" and not argument.startswith("--config="):
            continue
        if argument == "--config":
            value = sys.argv[index + 1] if index + 1 < len(sys.argv) else ""
            end = index + 2
        else:
            value = argument.partition("=")[2]
            end = index + 1
        if not value.strip() or value.startswith("--"):
            if sys.stderr is not None:
                print("--config 需要 TOML 配置文件路径。", file=sys.stderr)
            return 2
        config = Path(value).resolve()
        sys.argv[index:end] = ["--config", str(config)]
        break
    if config is None:
        config = default_config()
        sys.argv[1:1] = ["--config", str(config)]
    apply_public_auth_defaults(config)
    if Path(sys.executable).stem.lower().endswith("-cli"):
        from ragdb.cli import app
        app()
        return 0
    from ragdb.desktop.app import main as gui_main
    return gui_main()


if __name__ == "__main__":
    raise SystemExit(main())
