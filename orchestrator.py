"""Clodo PT — Multi-CLI Orchestrator (agy + claude).

Orchestrates already-authenticated local CLIs (`agy` and `claude`) inside the
same project working directory (`cwd`) using strict argument lists
(`subprocess.Popen(..., shell=False)`).
"""

from __future__ import annotations

import asyncio
import gc
import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncGenerator, Optional


# ---------------------------------------------------------------------------
# Model & Routing Definitions
# ---------------------------------------------------------------------------

MODEL_PROFILES: dict[str, dict[str, Any]] = {
    "gemini-4-neon": {
        "id": "gemini-4-neon",
        "label": "Gemini 4 Neon",
        "short_label": "Neon",
        "cli": "agy",
        "complexity": "normal",
        "role": "Orchestrateur & Code principal",
        "accent": "neon",
    },
    "claude-opus-5.5": {
        "id": "claude-opus-5.5",
        "label": "Claude Opus 5.5",
        "short_label": "Opus 5.5",
        "cli": "claude",
        "complexity": "complex",
        "role": "Escalade complexe",
        "accent": "opus",
    },
    "gemini-4-hydrogen": {
        "id": "gemini-4-hydrogen",
        "label": "Gemini 4 Hydrogen",
        "short_label": "Hydrogen",
        "cli": "agy",
        "complexity": "simple",
        "role": "Retouches légères",
        "accent": "hydrogen",
    },
}

COMPLEXITY_TO_MODEL: dict[str, str] = {
    "simple": "gemini-4-hydrogen",
    "normal": "gemini-4-neon",
    "complex": "claude-opus-5.5",
}

PLAN_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {
            "type": "string",
            "description": "Résumé court en français du plan d'exécution.",
        },
        "reasoning": {
            "type": "string",
            "description": "Justification brève du découpage et du choix des modèles.",
        },
        "steps": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "title": {"type": "string"},
                    "complexity": {
                        "type": "string",
                        "enum": ["simple", "normal", "complex"],
                    },
                    "prompt": {
                        "type": "string",
                        "description": "Instruction précise et autonome pour l'agent exécutant cette étape.",
                    },
                    "rationale": {
                        "type": "string",
                        "description": "Pourquoi ce niveau de complexité a été choisi.",
                    },
                },
                "required": ["id", "title", "complexity", "prompt"],
            },
        },
    },
    "required": ["summary", "steps"],
}

ANSI_ESCAPE_RE = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")

CLAUDE_ALLOWED_TOOLS = "Read,Edit,Write,Bash"


def strip_ansi(text: str) -> str:
    return ANSI_ESCAPE_RE.sub("", text)


# ---------------------------------------------------------------------------
# Safe Executable Resolution & Subprocess Helpers (Windows-safe, no shell=True)
# ---------------------------------------------------------------------------


def resolve_cli_executable(cli_name: str) -> Optional[str]:
    """Resolve a CLI binary on Windows/POSIX without invoking a shell."""
    found = shutil.which(cli_name)
    if found:
        return found

    if os.name == "nt":
        candidates: list[Path] = []
        appdata = os.environ.get("APPDATA")
        localappdata = os.environ.get("LOCALAPPDATA")
        userprofile = os.environ.get("USERPROFILE")

        search_dirs: list[Path] = []
        if appdata:
            search_dirs.append(Path(appdata) / "npm")
        if localappdata:
            search_dirs.append(Path(localappdata) / cli_name / "bin")
            search_dirs.append(Path(localappdata) / "Programs" / cli_name)
            search_dirs.append(Path(localappdata) / "Microsoft" / "WinGet" / "Links")
        if userprofile:
            search_dirs.append(Path(userprofile) / ".local" / "bin")
            search_dirs.append(Path(userprofile) / ".claude" / "local")
            search_dirs.append(Path(userprofile) / ".gemini" / "bin")

        for directory in search_dirs:
            for ext in (".exe", ".cmd", ".bat"):
                candidates.append(directory / f"{cli_name}{ext}")

        for candidate in candidates:
            if candidate.is_file():
                return str(candidate)
    else:
        # Under Linux systemd, PATH is minimal; also check common user install bins
        home = Path.home()
        linux_dirs = [
            home / ".local" / "bin",
            home / ".antigravity" / "bin",
            home / ".claude" / "local",
            home / ".npm-global" / "bin",
            Path("/usr/local/bin"),
        ]
        for directory in linux_dirs:
            candidate = directory / cli_name
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate)

    return None


def build_popen_args(executable: str, args: list[str]) -> list[str]:
    """Build a strict argument list for subprocess.Popen(..., shell=False).

    On Windows, CreateProcess cannot execute .cmd/.bat shims directly without
    passing them to cmd.exe /d /c as an explicit argument list (still with
    shell=False, avoiding shell string interpolation).
    """
    if os.name == "nt" and executable.lower().endswith((".cmd", ".bat")):
        comspec = os.environ.get("COMSPEC", "cmd.exe")
        return [comspec, "/d", "/c", executable, *args]
    return [executable, *args]


def _clean_env() -> dict[str, str]:
    env = os.environ.copy()
    env["NO_COLOR"] = "1"
    env["FORCE_COLOR"] = "0"
    env["PYTHONUNBUFFERED"] = "1"
    return env


def validate_cwd(cwd: str) -> Path:
    path = Path(cwd).expanduser().resolve()
    if not path.exists() or not path.is_dir():
        raise ValueError(f"Le dossier spécifié n'existe pas : {cwd}")
    return path


def inspect_cli(cli_name: str) -> dict[str, Any]:
    """Check whether `agy` or `claude` is installed and retrieve its version."""
    executable = resolve_cli_executable(cli_name)
    if not executable:
        return {
            "name": cli_name,
            "installed": False,
            "path": None,
            "version": None,
            "status": "missing",
            "detail": f"Commande '{cli_name}' introuvable dans le PATH.",
        }

    version: Optional[str] = None
    try:
        cmd = build_popen_args(executable, ["--version"])
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            shell=False,
            env=_clean_env(),
        )
        raw = (proc.stdout or proc.stderr or "").strip()
        if raw:
            version = strip_ansi(raw.splitlines()[0].strip())
    except Exception as exc:  # pragma: no cover - defensive
        return {
            "name": cli_name,
            "installed": True,
            "path": executable,
            "version": None,
            "status": "warning",
            "detail": f"Exécutable trouvé mais --version a échoué : {exc}",
        }

    return {
        "name": cli_name,
        "installed": True,
        "path": executable,
        "version": version or "disponible",
        "status": "ready",
        "detail": f"Prêt ({version or 'installé'})",
    }


def get_tailscale_info() -> dict[str, Any]:
    """Return lightweight Tailscale connectivity & IPv4 for the sidebar status card."""
    ts_exe = resolve_cli_executable("tailscale")
    if not ts_exe and os.name == "nt":
        candidate = Path(r"C:\Program Files\Tailscale\tailscale.exe")
        if candidate.is_file():
            ts_exe = str(candidate)
    if not ts_exe:
        return {"installed": False, "connected": False, "ip": None, "detail": "non installé"}

    try:
        proc = subprocess.run(
            build_popen_args(ts_exe, ["ip", "-4"]),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=4,
            shell=False,
        )
        ip = (proc.stdout or "").strip().splitlines()[0].strip() if proc.stdout.strip() else None
        if proc.returncode == 0 and ip:
            return {"installed": True, "connected": True, "ip": ip, "detail": f"connected ({ip})"}
        return {"installed": True, "connected": False, "ip": None, "detail": "déconnecté"}
    except Exception:
        return {"installed": True, "connected": False, "ip": None, "detail": "indisponible"}


def get_git_info(cwd: str) -> dict[str, Any]:
    """Return lightweight Git metadata for safety indicators in the UI."""
    try:
        cwd_path = validate_cwd(cwd)
    except ValueError as exc:
        return {"is_repo": False, "error": str(exc)}

    git_exe = resolve_cli_executable("git")
    if not git_exe:
        return {"is_repo": False, "error": "git introuvable"}

    def _run_git(git_args: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            build_popen_args(git_exe, git_args),
            cwd=str(cwd_path),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            shell=False,
        )

    check = _run_git(["rev-parse", "--is-inside-work-tree"])
    if check.returncode != 0 or check.stdout.strip().lower() != "true":
        return {"is_repo": False, "branch": None, "dirty": False, "changed_files": []}

    branch_proc = _run_git(["rev-parse", "--abbrev-ref", "HEAD"])
    branch = branch_proc.stdout.strip() or "HEAD"

    status_proc = _run_git(["status", "--porcelain"])
    lines = [ln for ln in status_proc.stdout.splitlines() if ln.strip()]
    return {
        "is_repo": True,
        "branch": branch,
        "dirty": len(lines) > 0,
        "changed_count": len(lines),
        "changed_files": lines[:50],
    }


def get_git_diff(cwd: str) -> dict[str, Any]:
    """Return `git diff` (unstaged + staged summary) for quick inspection."""
    cwd_path = validate_cwd(cwd)
    git_exe = resolve_cli_executable("git")
    if not git_exe:
        return {"ok": False, "diff": "", "error": "git introuvable"}

    proc = subprocess.run(
        build_popen_args(git_exe, ["diff", "HEAD"]),
        cwd=str(cwd_path),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=10,
        shell=False,
    )
    if proc.returncode != 0:
        # Repo might have no commits yet; fall back to plain `git diff`
        proc = subprocess.run(
            build_popen_args(git_exe, ["diff"]),
            cwd=str(cwd_path),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            shell=False,
        )
    return {"ok": True, "diff": proc.stdout}


def build_workspace_snapshot(cwd_path: Path, max_entries: int = 40) -> str:
    """Create a concise directory listing to help Gemini 4 Neon plan accurately."""
    ignored = {".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache"}
    entries: list[str] = []
    try:
        for entry in sorted(cwd_path.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
            if entry.name in ignored:
                continue
            suffix = "/" if entry.is_dir() else ""
            entries.append(f"- {entry.name}{suffix}")
            if len(entries) >= max_entries:
                entries.append("... (tronqué)")
                break
    except OSError:
        return "(impossible de lister le dossier)"
    return "\n".join(entries) if entries else "(dossier vide)"


# ---------------------------------------------------------------------------
# Command Builders per Model / Role
# ---------------------------------------------------------------------------


def build_planner_command(agy_exe: str, prompt: str) -> list[str]:
    schema_str = json.dumps(PLAN_JSON_SCHEMA, ensure_ascii=False)
    return build_popen_args(
        agy_exe,
        [
            "--model",
            "gemini-4-neon",
            "--output-format",
            "json",
            "--json-schema",
            schema_str,
            "-p",
            prompt,
        ],
    )


def build_step_command(
    model_id: str,
    prompt: str,
    agy_exe: Optional[str],
    claude_exe: Optional[str],
) -> tuple[list[str], str]:
    """Return (popen_args, display_command) for a step execution."""
    if model_id == "claude-opus-5.5":
        if not claude_exe:
            raise RuntimeError(
                "Le CLI `claude` est introuvable dans le PATH. "
                "Vérifie ton installation Claude Code ou force Gemini 4 Neon."
            )
        raw_args = [
            "-p",
            prompt,
            "--model",
            "opus",
            "--effort",
            "medium",
            "--allowedTools",
            CLAUDE_ALLOWED_TOOLS,
        ]
        display = f'claude -p "<prompt>" --model opus --effort medium --allowedTools "{CLAUDE_ALLOWED_TOOLS}"'
        return build_popen_args(claude_exe, raw_args), display

    # Gemini 4 Neon or Gemini 4 Hydrogen via `agy`
    if not agy_exe:
        raise RuntimeError(
            "Le CLI `agy` est introuvable dans le PATH. "
            "Vérifie ton installation Antigravity CLI."
        )
    agy_model = "gemini-4-hydrogen" if model_id == "gemini-4-hydrogen" else "gemini-4-neon"
    raw_args = [
        "--model",
        agy_model,
        "--mode=accept-edits",
        "-p",
        prompt,
    ]
    display = f'agy --model {agy_model} --mode=accept-edits -p "<prompt>"'
    return build_popen_args(agy_exe, raw_args), display


# ---------------------------------------------------------------------------
# Plan Parsing & Normalization
# ---------------------------------------------------------------------------


def _extract_json_object(raw_text: str) -> Optional[dict[str, Any]]:
    """Extract a JSON object from CLI stdout (handles wrapper objects or fences)."""
    cleaned = strip_ansi(raw_text).strip()
    if not cleaned:
        return None

    # Direct JSON parse
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            # Some CLIs wrap structured output in {"result": "..."} or {"response": "..."}
            if "steps" in parsed:
                return parsed
            for key in ("result", "response", "output", "text", "content", "structured_output"):
                nested = parsed.get(key)
                if isinstance(nested, dict) and "steps" in nested:
                    return nested
                if isinstance(nested, str):
                    inner = _extract_json_object(nested)
                    if inner:
                        return inner
    except json.JSONDecodeError:
        pass

    # Look for ```json ... ``` fenced block
    fence_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.DOTALL)
    if fence_match:
        try:
            parsed = json.loads(fence_match.group(1))
            if isinstance(parsed, dict) and "steps" in parsed:
                return parsed
        except json.JSONDecodeError:
            pass

    # Fallback: outermost { ... }
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        try:
            parsed = json.loads(cleaned[start : end + 1])
            if isinstance(parsed, dict) and "steps" in parsed:
                return parsed
        except json.JSONDecodeError:
            pass

    return None


def normalize_plan(raw_plan: dict[str, Any], user_message: str) -> dict[str, Any]:
    """Validate and enrich the structured plan with model metadata."""
    raw_steps = raw_plan.get("steps") or []
    normalized_steps: list[dict[str, Any]] = []

    for idx, step in enumerate(raw_steps, start=1):
        if not isinstance(step, dict):
            continue
        complexity = str(step.get("complexity", "normal")).lower().strip()
        if complexity not in COMPLEXITY_TO_MODEL:
            complexity = "normal"
        model_id = COMPLEXITY_TO_MODEL[complexity]
        profile = MODEL_PROFILES[model_id]
        normalized_steps.append(
            {
                "id": int(step.get("id", idx)),
                "title": str(step.get("title") or f"Étape {idx}").strip(),
                "complexity": complexity,
                "model": model_id,
                "model_label": profile["label"],
                "cli": profile["cli"],
                "prompt": str(step.get("prompt") or user_message).strip(),
                "rationale": str(step.get("rationale") or "").strip(),
                "status": "pending",
            }
        )

    if not normalized_steps:
        normalized_steps.append(
            {
                "id": 1,
                "title": "Exécution directe par Gemini 4 Neon",
                "complexity": "normal",
                "model": "gemini-4-neon",
                "model_label": MODEL_PROFILES["gemini-4-neon"]["label"],
                "cli": "agy",
                "prompt": user_message,
                "rationale": "Fallback par défaut sur l'orchestrateur principal.",
                "status": "pending",
            }
        )

    return {
        "summary": str(raw_plan.get("summary") or "Plan d'exécution généré par Gemini 4 Neon.").strip(),
        "reasoning": str(raw_plan.get("reasoning") or "").strip(),
        "steps": normalized_steps,
    }


def build_planner_prompt(
    user_message: str,
    cwd_path: Path,
    history: list[dict[str, Any]],
) -> str:
    """Build the system/planning prompt for Gemini 4 Neon."""
    snapshot = build_workspace_snapshot(cwd_path)
    recent_history_lines: list[str] = []
    for msg in history[-6:]:
        role = "Utilisateur" if msg.get("role") == "user" else "Assistant"
        content = str(msg.get("content") or "")[:500]
        recent_history_lines.append(f"{role}: {content}")
    history_block = "\n".join(recent_history_lines) if recent_history_lines else "(nouvelle conversation)"

    return (
        "Tu es Gemini 4 Neon, l'orchestrateur principal de Clodo PT.\n"
        "Analyse la demande utilisateur et le dossier de projet, puis retourne UNIQUEMENT "
        "un objet JSON valide respectant le schéma fourni.\n\n"
        "RÈGLES DE ROUTAGE STRICTES :\n"
        "- `simple` (Gemini 4 Hydrogen) : petits ajustements CSS, modifications de textes, "
        "renommages simples, questions rapides ou résumés courts.\n"
        "- `normal` (Gemini 4 Neon) : majorité du travail — analyse, création/modification de fichiers, "
        "logique métier standard, intégration front/back, UI/CSS courant, vérification globale.\n"
        "- `complex` (Claude Opus 5.5) : UNIQUEMENT pour les sous-tâches à forte difficulté "
        "(algorithmes délicats, bugs persistants complexes, refactorings critiques, ou design UI/layout très exigeant). "
        "Ne délègue à `complex` que si c'est réellement justifié.\n\n"
        "Privilégie un plan concis (1 à 4 étapes maximum). Chaque `prompt` d'étape doit être "
        "clair, ciblé et directement exécutable dans le dossier courant.\n\n"
        f"DOSSIER DE PROJET (`cwd`) : {cwd_path}\n"
        f"APERÇU DES FICHIERS :\n{snapshot}\n\n"
        f"HISTORIQUE RÉCENT :\n{history_block}\n\n"
        f"DEMANDE UTILISATEUR :\n{user_message}\n"
    )


# ---------------------------------------------------------------------------
# Subprocess Streaming Engine
# ---------------------------------------------------------------------------


@dataclass
class RunState:
    run_id: str
    cancelled: bool = False
    active_proc: Optional[subprocess.Popen[str]] = None
    output_chunks: list[str] = field(default_factory=list)


class Orchestrator:
    """Coordinates planning and multi-CLI execution with real-time streaming.

    Uses a strict global execution lock so `agy` and `claude` never run
    concurrently (critical on 1 GB RAM VMs such as GCP e2-micro).
    """

    def __init__(self) -> None:
        self._active_runs: dict[str, RunState] = {}
        self._execution_lock = asyncio.Lock()

    @property
    def is_busy(self) -> bool:
        return self._execution_lock.locked()

    def cancel_run(self, run_id: str) -> bool:
        state = self._active_runs.get(run_id)
        if not state:
            return False
        state.cancelled = True
        proc = state.active_proc
        if proc and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass
        return True

    async def _run_subprocess_stream(
        self,
        cmd: list[str],
        cwd: Path,
        state: RunState,
    ) -> AsyncGenerator[tuple[str, Any], None]:
        """Run a subprocess with `shell=False` and yield ('chunk', text) then ('exit', code)."""
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()

        def _worker() -> None:
            try:
                proc = subprocess.Popen(
                    cmd,
                    cwd=str(cwd),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    shell=False,
                    env=_clean_env(),
                )
            except Exception as exc:
                loop.call_soon_threadsafe(queue.put_nowait, ("error", str(exc)))
                return

            state.active_proc = proc
            try:
                assert proc.stdout is not None
                for line in iter(proc.stdout.readline, ""):
                    if state.cancelled:
                        break
                    clean_line = strip_ansi(line)
                    loop.call_soon_threadsafe(queue.put_nowait, ("chunk", clean_line))
                proc.stdout.close()
                if state.cancelled and proc.poll() is None:
                    proc.terminate()
                returncode = proc.wait()
                loop.call_soon_threadsafe(queue.put_nowait, ("exit", returncode))
            except Exception as exc:
                loop.call_soon_threadsafe(queue.put_nowait, ("error", str(exc)))
            finally:
                try:
                    if proc.stdout and not proc.stdout.closed:
                        proc.stdout.close()
                except Exception:
                    pass
                state.active_proc = None
                gc.collect()

        worker_task = asyncio.create_task(asyncio.to_thread(_worker))
        try:
            while True:
                kind, payload = await queue.get()
                yield kind, payload
                if kind in ("exit", "error"):
                    break
        finally:
            await worker_task

    async def _generate_plan(
        self,
        agy_exe: str,
        user_message: str,
        cwd_path: Path,
        history: list[dict[str, Any]],
        state: RunState,
    ) -> tuple[dict[str, Any], Optional[str]]:
        """Invoke Gemini 4 Neon in JSON schema mode to build an orchestration plan."""
        planner_prompt = build_planner_prompt(user_message, cwd_path, history)
        cmd = build_planner_command(agy_exe, planner_prompt)

        collected: list[str] = []
        exit_code = 0
        error_msg: Optional[str] = None

        async for kind, payload in self._run_subprocess_stream(cmd, cwd_path, state):
            if kind == "chunk":
                collected.append(payload)
            elif kind == "error":
                error_msg = str(payload)
                exit_code = 1
            elif kind == "exit":
                exit_code = int(payload)

        raw_stdout = "".join(collected)
        if state.cancelled:
            return normalize_plan({}, user_message), "Exécution annulée par l'utilisateur."

        parsed = _extract_json_object(raw_stdout)
        if parsed and exit_code == 0:
            return normalize_plan(parsed, user_message), None

        # Graceful fallback if JSON planning failed or returned non-JSON
        fallback_note = (
            error_msg
            or f"Planification JSON non structurée (code {exit_code}) — bascule sur exécution directe Gemini 4 Neon."
        )
        fallback_plan = normalize_plan(
            {
                "summary": "Exécution directe par Gemini 4 Neon",
                "reasoning": fallback_note,
                "steps": [
                    {
                        "id": 1,
                        "title": "Traiter la demande avec Gemini 4 Neon",
                        "complexity": "normal",
                        "prompt": user_message,
                        "rationale": "Fallback direct sur l'orchestrateur principal.",
                    }
                ],
            },
            user_message,
        )
        return fallback_plan, fallback_note

    async def stream_orchestration(
        self,
        run_id: str,
        user_message: str,
        cwd: str,
        history: list[dict[str, Any]],
        routing_mode: str = "auto",
        auto_escalate: bool = True,
    ) -> AsyncGenerator[dict[str, Any], None]:
        """Yield structured SSE events for a complete orchestrated turn."""
        state = RunState(run_id=run_id)
        self._active_runs[run_id] = state

        try:
            cwd_path = validate_cwd(cwd)
        except ValueError as exc:
            yield {"type": "error", "message": str(exc)}
            self._active_runs.pop(run_id, None)
            return

        if self._execution_lock.locked():
            yield {
                "type": "status",
                "model": "gemini-4-neon",
                "model_label": MODEL_PROFILES["gemini-4-neon"]["label"],
                "message": "Exécution séquentielle : en attente de la fin du processus CLI en cours…",
            }

        async with self._execution_lock:
            async for event in self._stream_orchestration_locked(
                state=state,
                run_id=run_id,
                user_message=user_message,
                cwd_path=cwd_path,
                history=history,
                routing_mode=routing_mode,
                auto_escalate=auto_escalate,
            ):
                yield event

    async def _stream_orchestration_locked(
        self,
        *,
        state: RunState,
        run_id: str,
        user_message: str,
        cwd_path: Path,
        history: list[dict[str, Any]],
        routing_mode: str,
        auto_escalate: bool,
    ) -> AsyncGenerator[dict[str, Any], None]:
        agy_exe = resolve_cli_executable("agy")
        claude_exe = resolve_cli_executable("claude")

        models_used: list[str] = []
        step_outputs: list[dict[str, Any]] = []
        plan: dict[str, Any]

        try:
            yield {
                "type": "run_start",
                "run_id": run_id,
                "cwd": str(cwd_path),
                "routing_mode": routing_mode,
            }

            # 1. Build or construct the Orchestration Plan
            if routing_mode in ("neon", "hydrogen", "opus"):
                forced_map = {
                    "neon": ("normal", "gemini-4-neon", "Mode forcé : Gemini 4 Neon"),
                    "hydrogen": ("simple", "gemini-4-hydrogen", "Mode forcé : Gemini 4 Hydrogen"),
                    "opus": ("complex", "claude-opus-5.5", "Mode forcé : Claude Opus 5.5"),
                }
                complexity, model_id, label = forced_map[routing_mode]
                plan = normalize_plan(
                    {
                        "summary": label,
                        "reasoning": "Sélection manuelle du modèle par l'utilisateur.",
                        "steps": [
                            {
                                "id": 1,
                                "title": label,
                                "complexity": complexity,
                                "prompt": user_message,
                                "rationale": "Routage manuel.",
                            }
                        ],
                    },
                    user_message,
                )
                yield {"type": "plan", "plan": plan}
            else:
                if not agy_exe:
                    yield {
                        "type": "error",
                        "message": (
                            "Le CLI `agy` est introuvable dans le PATH. "
                            "Installe/authentifie Antigravity CLI ou bascule manuellement sur Claude Opus 5.5."
                        ),
                    }
                    return

                yield {
                    "type": "status",
                    "model": "gemini-4-neon",
                    "model_label": MODEL_PROFILES["gemini-4-neon"]["label"],
                    "message": "Analyse du dépôt et génération du plan JSON par Gemini 4 Neon…",
                }
                if "gemini-4-neon" not in models_used:
                    models_used.append("gemini-4-neon")

                plan, plan_warning = await self._generate_plan(
                    agy_exe, user_message, cwd_path, history, state
                )
                if state.cancelled:
                    yield {"type": "cancelled", "message": "Orchestration interrompue."}
                    return

                yield {
                    "type": "plan",
                    "plan": plan,
                    "warning": plan_warning,
                }

            # 2. Execute each step in order
            previous_context: list[str] = []
            for step in plan["steps"]:
                if state.cancelled:
                    yield {"type": "cancelled", "message": "Orchestration interrompue."}
                    return

                step_id = step["id"]
                model_id = step["model"]
                profile = MODEL_PROFILES[model_id]

                if model_id not in models_used:
                    models_used.append(model_id)

                # Pass previous step summary so multi-step execution stays coherent
                effective_prompt = step["prompt"]
                if previous_context:
                    ctx_joined = "\n\n".join(previous_context[-2:])
                    effective_prompt = (
                        f"Contexte des étapes précédentes :\n{ctx_joined}\n\n"
                        f"Consigne pour cette étape ({step['title']}) :\n{step['prompt']}"
                    )

                try:
                    cmd, display_cmd = build_step_command(
                        model_id, effective_prompt, agy_exe, claude_exe
                    )
                except RuntimeError as exc:
                    step["status"] = "failed"
                    yield {
                        "type": "step_error",
                        "step_id": step_id,
                        "model": model_id,
                        "message": str(exc),
                    }
                    yield {"type": "error", "message": str(exc)}
                    return

                step["status"] = "running"
                yield {
                    "type": "step_start",
                    "step_id": step_id,
                    "title": step["title"],
                    "complexity": step["complexity"],
                    "model": model_id,
                    "model_label": profile["label"],
                    "cli": profile["cli"],
                    "command": display_cmd,
                }

                t0 = time.monotonic()
                step_buffer: list[str] = []
                exit_code = 0
                step_err: Optional[str] = None

                async for kind, payload in self._run_subprocess_stream(cmd, cwd_path, state):
                    if kind == "chunk":
                        step_buffer.append(payload)
                        yield {
                            "type": "token",
                            "step_id": step_id,
                            "model": model_id,
                            "content": payload,
                        }
                    elif kind == "error":
                        step_err = str(payload)
                        exit_code = 1
                    elif kind == "exit":
                        exit_code = int(payload)

                duration_ms = int((time.monotonic() - t0) * 1000)
                step_text = "".join(step_buffer).strip()

                if state.cancelled:
                    step["status"] = "cancelled"
                    yield {"type": "cancelled", "message": "Orchestration interrompue."}
                    return

                # Automatic escalation to Claude Opus 5.5 if a Neon `normal` step fails
                if (
                    exit_code != 0
                    and auto_escalate
                    and routing_mode == "auto"
                    and model_id == "gemini-4-neon"
                    and claude_exe
                ):
                    yield {
                        "type": "status",
                        "model": "claude-opus-5.5",
                        "model_label": MODEL_PROFILES["claude-opus-5.5"]["label"],
                        "message": (
                            f"Étape {step_id} en échec avec Gemini 4 Neon (code {exit_code}) — "
                            "escalade automatique vers Claude Opus 5.5…"
                        ),
                    }
                    if "claude-opus-5.5" not in models_used:
                        models_used.append("claude-opus-5.5")

                    escalated_prompt = (
                        f"Escalade après échec de Gemini 4 Neon (code {exit_code}).\n"
                        f"Sortie / erreur précédente :\n{(step_text or step_err or '')[-2000:]}\n\n"
                        f"Consigne ciblée à résoudre :\n{effective_prompt}"
                    )
                    esc_cmd, esc_display = build_step_command(
                        "claude-opus-5.5", escalated_prompt, agy_exe, claude_exe
                    )
                    step["model"] = "claude-opus-5.5"
                    step["model_label"] = MODEL_PROFILES["claude-opus-5.5"]["label"]
                    step["complexity"] = "complex"
                    step["escalated"] = True

                    yield {
                        "type": "step_start",
                        "step_id": step_id,
                        "title": f"{step['title']} (escalade Opus 5.5)",
                        "complexity": "complex",
                        "model": "claude-opus-5.5",
                        "model_label": MODEL_PROFILES["claude-opus-5.5"]["label"],
                        "cli": "claude",
                        "command": esc_display,
                        "escalated": True,
                    }

                    esc_buffer: list[str] = []
                    t0 = time.monotonic()
                    exit_code = 0
                    step_err = None
                    async for kind, payload in self._run_subprocess_stream(
                        esc_cmd, cwd_path, state
                    ):
                        if kind == "chunk":
                            esc_buffer.append(payload)
                            yield {
                                "type": "token",
                                "step_id": step_id,
                                "model": "claude-opus-5.5",
                                "content": payload,
                            }
                        elif kind == "error":
                            step_err = str(payload)
                            exit_code = 1
                        elif kind == "exit":
                            exit_code = int(payload)
                    duration_ms = int((time.monotonic() - t0) * 1000)
                    step_text = "".join(esc_buffer).strip()

                step["status"] = "done" if exit_code == 0 else "failed"
                step["duration_ms"] = duration_ms
                step["exit_code"] = exit_code

                step_outputs.append(
                    {
                        "step_id": step_id,
                        "title": step["title"],
                        "model": step["model"],
                        "model_label": step["model_label"],
                        "complexity": step["complexity"],
                        "output": step_text or (step_err or ""),
                        "exit_code": exit_code,
                        "duration_ms": duration_ms,
                    }
                )

                if step_text:
                    previous_context.append(f"[{step['title']}]\n{step_text[-1200:]}")

                yield {
                    "type": "step_done",
                    "step_id": step_id,
                    "status": step["status"],
                    "exit_code": exit_code,
                    "duration_ms": duration_ms,
                    "error": step_err,
                }

            # 3. Assemble final assistant text
            if len(step_outputs) == 1:
                final_content = step_outputs[0]["output"]
            else:
                sections: list[str] = []
                for item in step_outputs:
                    sections.append(
                        f"### {item['step_id']}. {item['title']} — `{item['model_label']}`\n\n"
                        f"{item['output'] or '_Aucune sortie textuelle._'}"
                    )
                final_content = "\n\n---\n\n".join(sections)

            yield {
                "type": "done",
                "content": final_content,
                "plan": plan,
                "models_used": models_used,
                "git": get_git_info(str(cwd_path)),
            }
        finally:
            self._active_runs.pop(run_id, None)
