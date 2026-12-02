"""Run the real application on private loopback ports under the shared validation cap."""

from __future__ import annotations

import argparse
import os
import secrets
import shutil
import socket
import sqlite3
import subprocess
from contextlib import ExitStack
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

import uvicorn

from app.config import ConfigurationError, Settings
from app.evaluation_ledger import EvaluationBudgetRejected, EvaluationLedger, charge_evaluation
from scripts.check_personal_openai import _local_evaluation_ledger

PORTS = {"preview": (18329, 15329), "smoke": (18278, 15278)}
_LOCAL_RUNTIME = {"PATH", "SYSTEMROOT", "WINDIR", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "TEMP", "TMP", "PATHEXT"}
_APPLICATION_PREFIXES = (
    "ADAPTIVE_CORE_", "DIALOGUE_", "OPENAI_", "APP_ENABLE_", "VISION_", "REFLECTION_", "MEMORY_", "EXPERIENCE_",
    "PROACTIVE_", "VOICEVOX_", "TRANSCRIPTION_", "SEMANTIC_",
)


def _frontend_environment(backend_port: int, web_port: int, token: str) -> dict[str, str]:
    env = {name: value for name, value in os.environ.items() if name.upper() in _LOCAL_RUNTIME}
    return {
        **env, "BACKEND_PROXY_TARGET": f"http://127.0.0.1:{backend_port}",
        "ADAPTIVE_CORE_WEB_TOKEN": token, "ADAPTIVE_TRIAL_WEB_PORT": str(web_port),
    }


def _check_ports(ports: tuple[int, int]) -> None:
    with ExitStack() as stack:
        for port in ports:
            listener = stack.enter_context(socket.socket())
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            listener.bind(("127.0.0.1", port))


def memory_lab_ledger() -> EvaluationLedger:
    local = os.getenv("LOCALAPPDATA")
    directory = (Path(local) if local else Path.home() / ".local" / "state") / "AdaptiveCharacterLab"
    directory.mkdir(parents=True, exist_ok=True)
    return EvaluationLedger(directory / "character-memory-validation-v1.sqlite3", Decimal("5"))


def _run(profile: str, *, luna: bool = False, memory_lab: bool = False) -> None:
    root = Path(__file__).resolve().parents[2]
    client = root / "frontend"
    node = shutil.which("node")
    if not node or not (client / "node_modules" / "vite").is_dir():
        raise RuntimeError("Install Node and the project's frontend dependencies before starting this trial.")
    backend_port, web_port = PORTS[profile]
    _check_ports((backend_port, web_port))
    for name in tuple(os.environ):
        if name.startswith(_APPLICATION_PREFIXES):
            del os.environ[name]
    if Settings.from_env().openai_credential_state != "configured":
        raise RuntimeError("The personal OpenAI Project is not configured.")
    ledger = memory_lab_ledger() if memory_lab else _local_evaluation_ledger(Decimal(10))
    web_token, desktop_token = secrets.token_urlsafe(48), secrets.token_urlsafe(48)
    with ExitStack() as stack:
        database = (
            ledger.path.with_name("experience-preview-v1.sqlite3") if profile == "preview"
            else Path(stack.enter_context(TemporaryDirectory(
                prefix="adaptive-synthetic-", ignore_cleanup_errors=True,
            ))) / "test.sqlite3"
        )
        os.environ.update({
            "ADAPTIVE_EVALUATION_REQUIRED": "1", "ADAPTIVE_CORE_WEB_TOKEN": web_token,
            "ADAPTIVE_CORE_DESKTOP_TOKEN": desktop_token, "DIALOGUE_PROVIDER": "openai",
            "MEMORY_DB_PATH": str(database), "PROACTIVE_OPENAI_MODEL": "gpt-6-luna",
            "EXPERIENCE_REFLECTION_MODEL": "gpt-6-luna", "APP_ENABLE_OPENAI_VISION": "1",
            "VOICEVOX_BASE_URL": "http://127.0.0.1:50029",
        })
        if luna:
            os.environ.update({"OPENAI_MODEL": "gpt-6-luna", "OPENAI_DIALOGUE_EFFORT": "none"})
        if memory_lab:
            os.environ.update({"OPENAI_DEEP_MODEL": "gpt-6.2-astra", "APP_ENABLE_OPENAI_VISION": "0"})
        frontend = subprocess.Popen(
            [node, "scripts/personal-trial.mjs"], cwd=client,
            env=_frontend_environment(backend_port, web_port, web_token),
        )
        try:
            with charge_evaluation(ledger):
                uvicorn.run(
                    "app.main:app", host="127.0.0.1", port=backend_port, workers=1, proxy_headers=False,
                    access_log=False, timeout_graceful_shutdown=4,
                )
        finally:
            if frontend.poll() is None:
                frontend.terminate()
                try:
                    frontend.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    frontend.kill()
                    frontend.wait()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", choices=PORTS)
    parser.add_argument("--luna", action="store_true", help="Compare the same isolated Smoke with Luna.")
    parser.add_argument("--memory-lab", action="store_true", help="Use the separate USD 5 Phase 2 synthetic allowance.")
    args = parser.parse_args()
    if ((args.luna or args.memory_lab) and args.profile != "smoke") or (args.luna and args.memory_lab):
        parser.error("Select at most one comparison mode, only on disposable Smoke.")
    try:
        _run(args.profile, luna=args.luna, memory_lab=args.memory_lab)
    except KeyboardInterrupt:
        return
    except (ConfigurationError, EvaluationBudgetRejected, RuntimeError, OSError, sqlite3.Error):
        parser.exit(
            2, "Trial did not start or stopped; check dependencies, loopback ports, and local evaluation cap.\n",
        )


if __name__ == "__main__":
    main()
