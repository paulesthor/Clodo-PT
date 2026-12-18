"""Clodo PT — Multi-CLI Orchestrator (agy + claude).

Orchestrates already-authenticated local CLIs (`agy` and `claude`) inside the
same project working directory (`cwd`) using strict argument lists
(`subprocess.Popen(..., shell=False)`).

Key reliability features:
- Strict global sequential lock (`_execution_lock`) so `agy` and `claude` never
  run concurrently (critical on 1 GB RAM VMs and avoids conflicting edits).
- Fast JSON planning via `agy --model gemini-4-neon --effort low`.
- Real-time token streaming via `agy --output-format stream-json`.
- Automatic fallback from Claude Opus 5.5 -> Gemini 4 Neon (`--effort high`)
  when Claude hits its 5-hour quota limit.
- Subprocess watchdog timeout & clean termination on cancel/disconnect.
- Windows command-line length safety & `.cmd`/`.bat` shim handling.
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
import uuid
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
QUOTA_ERROR_RE = re.compile(
    r"(5-hour limit|rate limit|quota exceeded|usage limit|too many requests|resets \d{1,2}:\d{2})",
    re.IGNORECASE,
)
QUOTA_RESET_RE = re.compile(
    r"(resets?\s+[^\n\r\.]{3,45})",
    re.IGNORECASE,
)

CLAUDE_ALLOWED_TOOLS = "Read,Edit,Write,Bash"
MAX_CMD_PROMPT_CHARS = 6500
PLAN_TIMEOUT_SEC = 120
STEP_TIMEOUT_SEC = 300
MAX_GIT_DIFF_BYTES = 200_000


def strip_ansi(text: str) -> str:
    return ANSI_ESCAPE_RE.sub("", text)


def is_quota_error(text: str) -> bool:
    return bool(QUOTA_ERROR_RE.search(text or ""))


def extract_quota_reset_label(text: str) -> str:
    match = QUOTA_RESET_RE.search(text or "")
    if match:
        return match.group(1).strip()
    return "limite temporaire atteinte"


class QuotaTracker:
    """Tracks live quota/rate-limit events per model and persists them to disk."""

    def __init__(self, state_path: Optional[Path] = None) -> None:
        self._path = state_path
        self._state: dict[str, dict[str, Any]] = {}
        self._load()

    def _load(self) -> None:
        if not self._path or not self._path.exists():
            return
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                self._state = data
        except (OSError, json.JSONDecodeError):
            self._state = {}

    def _save(self) -> None:
        if not self._path:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._state, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self._path)
        except OSError:
            pass

    def record_limit(self, model_id: str, raw_error: str) -> dict[str, Any]:
        entry = {
            "limited": True,
            "reset_label": extract_quota_reset_label(raw_error),
            "detail": (raw_error or "").strip()[:180],
            "updated_at": time.time(),
        }
        self._state[model_id] = entry
        self._save()
        return entry

    def record_ok(self, model_id: str) -> None:
        if model_id in self._state and self._state[model_id].get("limited"):
            self._state[model_id] = {
                "limited": False,
                "reset_label": None,
                "detail": None,
                "updated_at": time.time(),
            }
            self._save()

    def snapshot(self) -> dict[str, dict[str, Any]]:
        # Auto-expire stale limits older than 5.5 hours
        now = time.time()
        changed = False
        for model_id, info in list(self._state.items()):
            if info.get("limited") and (now - float(info.get("updated_at") or 0)) > 19800:
                info["limited"] = False
                info["reset_label"] = None
                changed = True
        if changed:
            self._save()
        return dict(self._state)

    def is_limited(self, model_id: str) -> bool:
        snap = self.snapshot()
        return bool(snap.get(model_id, {}).get("limited"))

    def reset_label(self, model_id: str) -> Optional[str]:
        snap = self.snapshot()
        info = snap.get(model_id) or {}
        return info.get("reset_label") if info.get("limited") else None


def format_attachments_context(attachments: Optional[list[dict[str, Any]]]) -> str:
    """Format uploaded attachment paths so agy/claude can inspect them via read_file/Read."""
    if not attachments:
        return ""
    lines = [
        "Pièces jointes fournies par l'utilisateur (utilise read_file / Read pour inspecter ces fichiers ou images) :"
    ]
    for att in attachments:
        name = att.get("name") or "fichier"
        path = att.get("path") or ""
        mime = att.get("mime_type") or ""
        if path:
            lines.append(f"- {name} ({mime}) : {path}")
    return "\n".join(lines) + "\n\n"


def clamp_prompt(prompt: str, max_chars: int = MAX_CMD_PROMPT_CHARS) -> str:
    """Prevent Windows CreateProcess WinError 206 on very long command lines."""
    if len(prompt) <= max_chars:
        return prompt
    head = prompt[: max_chars - 300]
    tail = prompt[-240:]
    return f"{head}\n\n[… contexte tronqué pour limite ligne de commande …]\n\n{tail}"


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
    """Build a strict argument list for subprocess.Popen(..., shell=False)."""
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
    except Exception as exc:  # pragma: no cover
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
    """Return `git diff` (capped to avoid freezing the browser on huge diffs)."""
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
    diff_text = proc.stdout
    truncated = False
    if len(diff_text) > MAX_GIT_DIFF_BYTES:
        diff_text = diff_text[:MAX_GIT_DIFF_BYTES] + "\n\n... [diff tronqué à 200 Ko]"
        truncated = True
    return {"ok": True, "diff": diff_text, "truncated": truncated}


def build_workspace_snapshot(cwd_path: Path, max_entries: int = 35) -> str:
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


def build_planner_command(
    agy_exe: str,
    prompt: str,
    planner_model: str = "gemini-4-hydrogen",
) -> list[str]:
    """Build JSON-schema planner command (Hydrogen by default for ultra-fast routing)."""
    schema_str = json.dumps(PLAN_JSON_SCHEMA, ensure_ascii=False)
    args = [
        "--model",
        planner_model,
    ]
    if planner_model == "gemini-4-neon":
        args.extend(["--effort", "low"])
    args.extend(
        [
            "--print-timeout",
            f"{PLAN_TIMEOUT_SEC}s",
            "--output-format",
            "json",
            "--json-schema",
            schema_str,
            "-p",
            clamp_prompt(prompt),
        ]
    )
    return build_popen_args(agy_exe, args)


def build_step_command(
    model_id: str,
    prompt: str,
    agy_exe: Optional[str],
    claude_exe: Optional[str],
    *,
    effort: Optional[str] = None,
    stream_json: bool = True,
    resume_session_id: Optional[str] = None,
    new_session_id: Optional[str] = None,
) -> tuple[list[str], str]:
    """Return (popen_args, display_command) for a step execution."""
    safe_prompt = clamp_prompt(prompt)

    if model_id == "claude-opus-5.5":
        if not claude_exe:
            raise RuntimeError(
                "Le CLI `claude` est introuvable dans le PATH. "
                "Vérifie ton installation Claude Code ou force Gemini 4 Neon."
            )
        claude_effort = effort if effort in ("low", "medium", "high", "max") else "medium"
        raw_args = [
            "-p",
            safe_prompt,
            "--model",
            "opus",
            "--effort",
            claude_effort,
            "--allowedTools",
            CLAUDE_ALLOWED_TOOLS,
        ]
        if resume_session_id:
            raw_args.extend(["--resume", resume_session_id])
        elif new_session_id:
            raw_args.extend(["--session-id", new_session_id])

        sess_part = f" --resume {resume_session_id[:8]}" if resume_session_id else ""
        display = (
            f'claude -p "<prompt>" --model opus --effort {claude_effort}{sess_part} '
            f'--allowedTools "{CLAUDE_ALLOWED_TOOLS}"'
        )
        return build_popen_args(claude_exe, raw_args), display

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
        "--print-timeout",
        f"{STEP_TIMEOUT_SEC}s",
    ]
    if resume_session_id:
        raw_args.extend(["--resume", resume_session_id])
    if effort and effort in ("none", "low", "medium", "high", "xhigh", "max"):
        raw_args.extend(["--effort", effort])
    if stream_json:
        raw_args.extend(["--output-format", "stream-json"])
    raw_args.extend(["-p", safe_prompt])

    eff_part = f" --effort {effort}" if (effort and effort != "auto") else ""
    sess_part = f" --resume {resume_session_id[:8]}" if resume_session_id else ""
    display = f'agy --model {agy_model}{eff_part}{sess_part} --mode=accept-edits -p "<prompt>"'
    return build_popen_args(agy_exe, raw_args), display


# ---------------------------------------------------------------------------
# NDJSON Stream Parser for `agy --output-format stream-json`
# ---------------------------------------------------------------------------


def parse_agy_stream_line(line: str) -> dict[str, Any]:
    """Parse a single NDJSON line from `agy --output-format stream-json`.

    Returns one of:
    - {"kind": "delta", "text": "..."}
    - {"kind": "tool", "name": "..."}
    - {"kind": "result", "response": "...", "status": "..."}
    - {"kind": "raw", "text": "..."}   (non-JSON fallback, e.g. stderr notice)
    - {"kind": "ignore"}
    """
    stripped = line.strip()
    if not stripped:
        return {"kind": "ignore"}
    try:
        obj = json.loads(stripped)
    except json.JSONDecodeError:
        return {"kind": "raw", "text": line}

    if not isinstance(obj, dict):
        return {"kind": "ignore"}

    event_name = obj.get("event")
    if event_name == "init":
        conv_id = obj.get("conversation_id")
        if isinstance(conv_id, str) and conv_id:
            return {"kind": "init", "conversation_id": conv_id}
        return {"kind": "ignore"}

    if event_name == "step_update":
        su = obj.get("step_update") or {}
        delta = su.get("text_delta")
        if isinstance(delta, str) and delta:
            return {"kind": "delta", "text": delta}
        step_type = str(su.get("step_type") or "")
        state = str(su.get("state") or "")
        if step_type and step_type not in ("user_input", "agent_response") and state == "ACTIVE":
            return {"kind": "tool", "name": step_type}
        return {"kind": "ignore"}

    if event_name == "result":
        res = obj.get("result") or {}
        return {
            "kind": "result",
            "status": str(res.get("status") or ""),
            "response": str(res.get("response") or ""),
            "conversation_id": res.get("conversation_id") or obj.get("conversation_id"),
        }

    return {"kind": "ignore"}


# ---------------------------------------------------------------------------
# Plan Parsing & Normalization
# ---------------------------------------------------------------------------


def _extract_json_object(raw_text: str) -> Optional[dict[str, Any]]:
    """Extract a JSON object from CLI stdout (handles wrapper objects or fences)."""
    cleaned = strip_ansi(raw_text).strip()
    if not cleaned:
        return None

    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            if "steps" in parsed:
                return parsed
            for key in ("structured_output", "result", "response", "output", "text", "content"):
                nested = parsed.get(key)
                if isinstance(nested, dict) and "steps" in nested:
                    return nested
                if isinstance(nested, str):
                    inner = _extract_json_object(nested)
                    if inner:
                        return inner
    except json.JSONDecodeError:
        pass

    fence_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.DOTALL)
    if fence_match:
        try:
            parsed = json.loads(fence_match.group(1))
            if isinstance(parsed, dict) and "steps" in parsed:
                return parsed
        except json.JSONDecodeError:
            pass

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
        explicit_model = str(step.get("model") or "").strip()
        complexity = str(step.get("complexity", "normal")).lower().strip()
        if complexity not in COMPLEXITY_TO_MODEL:
            complexity = "normal"
        if explicit_model in MODEL_PROFILES:
            model_id = explicit_model
            complexity = MODEL_PROFILES[model_id]["complexity"]
        else:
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
    for msg in history[-4:]:
        role = "Utilisateur" if msg.get("role") == "user" else "Assistant"
        content = str(msg.get("content") or "")[:360]
        recent_history_lines.append(f"{role}: {content}")
    history_block = "\n".join(recent_history_lines) if recent_history_lines else "(nouvelle conversation)"

    return (
        "Tu es Gemini 4 Neon, l'orchestrateur principal de Clodo PT.\n"
        "Retourne UNIQUEMENT un objet JSON valide respectant le schéma fourni (aucun outil nécessaire).\n\n"
        "RÈGLES DE ROUTAGE STRICTES :\n"
        "- `simple` (Gemini 4 Hydrogen) : questions rapides, vérifications simples, petits ajustements CSS/textes, renommages ou résumés.\n"
        "- `normal` (Gemini 4 Neon) : majorité du travail — création/modification de fichiers, logique métier, intégration front/back, UI courante.\n"
        "- `complex` (Claude Opus 5.5) : UNIQUEMENT pour les sous-tâches très difficiles (algorithmes délicats, bugs persistants, refactorings critiques).\n\n"
        "Privilégie 1 seule étape quand la demande est simple, 2 à 4 étapes max sinon.\n\n"
        f"DOSSIER (`cwd`) : {cwd_path}\n"
        f"FICHIERS :\n{snapshot}\n\n"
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

    def __init__(self, quota_state_path: Optional[Path] = None) -> None:
        self._active_runs: dict[str, RunState] = {}
        self._execution_lock = asyncio.Lock()
        self.quotas = QuotaTracker(quota_state_path)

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
        timeout_sec: int = STEP_TIMEOUT_SEC,
    ) -> AsyncGenerator[tuple[str, Any], None]:
        """Run a subprocess with `shell=False`, watchdog timeout, and line streaming."""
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
                returncode = proc.wait(timeout=10)
                loop.call_soon_threadsafe(queue.put_nowait, ("exit", returncode))
            except subprocess.TimeoutExpired:
                proc.kill()
                loop.call_soon_threadsafe(queue.put_nowait, ("error", "Sous-processus expiré (timeout)."))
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
        deadline = time.monotonic() + timeout_sec
        try:
            while True:
                remaining = max(0.1, deadline - time.monotonic())
                try:
                    kind, payload = await asyncio.wait_for(queue.get(), timeout=remaining)
                except asyncio.TimeoutError:
                    state.cancelled = True
                    proc = state.active_proc
                    if proc and proc.poll() is None:
                        try:
                            proc.terminate()
                        except OSError:
                            pass
                    yield "error", f"Délai d'exécution dépassé ({timeout_sec}s)."
                    break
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
        planner_model: str = "gemini-4-hydrogen",
    ) -> tuple[dict[str, Any], Optional[str]]:
        """Invoke the chosen planner model (Hydrogen or Neon) in JSON schema mode."""
        planner_prompt = build_planner_prompt(user_message, cwd_path, history)
        cmd = build_planner_command(agy_exe, planner_prompt, planner_model=planner_model)

        collected: list[str] = []
        exit_code = 0
        error_msg: Optional[str] = None

        async for kind, payload in self._run_subprocess_stream(
            cmd, cwd_path, state, timeout_sec=PLAN_TIMEOUT_SEC
        ):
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

    async def _execute_cli_step(
        self,
        *,
        step_id: int,
        model_id: str,
        cmd: list[str],
        cwd_path: Path,
        state: RunState,
        is_agy_stream: bool,
    ) -> AsyncGenerator[dict[str, Any], None]:
        """Run a single CLI step and yield token/status/step_result events."""
        buffer: list[str] = []
        raw_fallback: list[str] = []
        final_result_text: Optional[str] = None
        captured_session_id: Optional[str] = None
        exit_code = 0
        step_err: Optional[str] = None

        async for kind, payload in self._run_subprocess_stream(cmd, cwd_path, state):
            if kind == "chunk":
                if is_agy_stream:
                    parsed = parse_agy_stream_line(payload)
                    pkind = parsed["kind"]
                    if pkind == "init" and parsed.get("conversation_id"):
                        captured_session_id = parsed["conversation_id"]
                    elif pkind == "delta":
                        buffer.append(parsed["text"])
                        yield {
                            "type": "token",
                            "step_id": step_id,
                            "model": model_id,
                            "content": parsed["text"],
                        }
                    elif pkind == "tool":
                        yield {
                            "type": "status",
                            "model": model_id,
                            "model_label": MODEL_PROFILES[model_id]["label"],
                            "message": f"Outil actif : {parsed['name']}…",
                        }
                    elif pkind == "result":
                        if parsed.get("conversation_id"):
                            captured_session_id = parsed["conversation_id"]
                        if parsed.get("response"):
                            final_result_text = parsed["response"]
                    elif pkind == "raw":
                        raw_fallback.append(parsed["text"])
                else:
                    buffer.append(payload)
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

        text = "".join(buffer).strip()
        if not text and final_result_text:
            text = final_result_text.strip()
            yield {
                "type": "token",
                "step_id": step_id,
                "model": model_id,
                "content": text,
            }
        elif not text and raw_fallback:
            text = "".join(raw_fallback).strip()
            yield {
                "type": "token",
                "step_id": step_id,
                "model": model_id,
                "content": text,
            }

        yield {
            "type": "_internal_step_result",
            "text": text,
            "exit_code": exit_code,
            "error": step_err,
            "session_id": captured_session_id,
        }

    async def stream_orchestration(
        self,
        run_id: str,
        user_message: str,
        cwd: str,
        history: list[dict[str, Any]],
        routing_mode: str = "auto_fast",
        auto_escalate: bool = True,
        effort: str = "auto",
        attachments: Optional[list[dict[str, Any]]] = None,
        plan_only: bool = False,
        prebuilt_plan: Optional[dict[str, Any]] = None,
        agy_session_id: Optional[str] = None,
        claude_session_id: Optional[str] = None,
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

        enriched_message = format_attachments_context(attachments) + user_message

        async with self._execution_lock:
            async for event in self._stream_orchestration_locked(
                state=state,
                run_id=run_id,
                user_message=enriched_message,
                cwd_path=cwd_path,
                history=history,
                routing_mode=routing_mode,
                auto_escalate=auto_escalate,
                effort=effort,
                plan_only=plan_only,
                prebuilt_plan=prebuilt_plan,
                agy_session_id=agy_session_id,
                claude_session_id=claude_session_id,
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
        effort: str = "auto",
        plan_only: bool = False,
        prebuilt_plan: Optional[dict[str, Any]] = None,
        agy_session_id: Optional[str] = None,
        claude_session_id: Optional[str] = None,
    ) -> AsyncGenerator[dict[str, Any], None]:
        agy_exe = resolve_cli_executable("agy")
        claude_exe = resolve_cli_executable("claude")

        models_used: list[str] = []
        step_outputs: list[dict[str, Any]] = []
        current_agy_session = agy_session_id
        current_claude_session = claude_session_id
        plan: dict[str, Any]

        try:
            yield {
                "type": "run_start",
                "run_id": run_id,
                "cwd": str(cwd_path),
                "routing_mode": routing_mode,
            }

            strict_map = {
                "strict_neon": ("normal", "gemini-4-neon", "Mode strict : Gemini 4 Neon uniquement"),
                "neon": ("normal", "gemini-4-neon", "Mode strict : Gemini 4 Neon uniquement"),
                "strict_hydrogen": ("simple", "gemini-4-hydrogen", "Mode strict : Gemini 4 Hydrogen uniquement"),
                "hydrogen": ("simple", "gemini-4-hydrogen", "Mode strict : Gemini 4 Hydrogen uniquement"),
                "strict_opus": ("complex", "claude-opus-5.5", "Mode strict : Claude Opus 5.5 uniquement"),
                "opus": ("complex", "claude-opus-5.5", "Mode strict : Claude Opus 5.5 uniquement"),
            }
            is_strict = routing_mode in strict_map

            # 1. Build, reuse, or construct the Orchestration Plan
            if prebuilt_plan is not None:
                plan = normalize_plan(prebuilt_plan, user_message)
                yield {"type": "plan", "plan": plan}
            elif is_strict:
                complexity, model_id, label = strict_map[routing_mode]
                plan = normalize_plan(
                    {
                        "summary": label,
                        "reasoning": "Mode strict activé : aucun autre modèle ne sera appelé.",
                        "steps": [
                            {
                                "id": 1,
                                "title": label,
                                "complexity": complexity,
                                "prompt": user_message,
                                "rationale": "Routage strict (1 seul modèle).",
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
                            "Installe/authentifie Antigravity CLI ou passe en mode strict Claude Opus 5.5."
                        ),
                    }
                    return

                planner_model = (
                    "gemini-4-neon" if routing_mode == "auto_neon" else "gemini-4-hydrogen"
                )
                planner_label = MODEL_PROFILES[planner_model]["label"]
                yield {
                    "type": "status",
                    "model": planner_model,
                    "model_label": planner_label,
                    "message": f"Analyse & découpage rapide par {planner_label}…",
                }
                if planner_model not in models_used:
                    models_used.append(planner_model)

                plan, plan_warning = await self._generate_plan(
                    agy_exe,
                    user_message,
                    cwd_path,
                    history,
                    state,
                    planner_model=planner_model,
                )
                if state.cancelled:
                    yield {"type": "cancelled", "message": "Orchestration interrompue."}
                    return

                # Quota-aware pre-routing on planned steps in Auto modes
                if self.quotas.is_limited("claude-opus-5.5") and agy_exe:
                    reset_lbl = self.quotas.reset_label("claude-opus-5.5") or "temporaire"
                    for st in plan["steps"]:
                        if st["model"] == "claude-opus-5.5":
                            st["model"] = "gemini-4-neon"
                            st["model_label"] = "Gemini 4 Neon (quota Opus)"
                            st["cli"] = "agy"
                            st["pre_rerouted_high"] = True
                            st["rationale"] = (
                                f"Claude Opus en limite de quota ({reset_lbl}) — "
                                "routé directement vers Gemini 4 Neon (effort high)."
                            )

                if plan_only:
                    yield {
                        "type": "plan_review",
                        "plan": plan,
                        "warning": plan_warning,
                    }
                    return

                yield {
                    "type": "plan",
                    "plan": plan,
                    "warning": plan_warning,
                }

            # 2. Execute each step sequentially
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

                effective_prompt = step["prompt"]
                if previous_context:
                    ctx_joined = "\n\n".join(previous_context[-2:])
                    effective_prompt = (
                        f"Contexte des étapes précédentes :\n{ctx_joined}\n\n"
                        f"Consigne pour cette étape ({step['title']}) :\n{step['prompt']}"
                    )

                step_effort = None if effort == "auto" else effort
                if step.get("pre_rerouted_high") and step_effort is None:
                    step_effort = "high"

                is_agy = profile["cli"] == "agy"
                resume_id = current_agy_session if is_agy else current_claude_session
                new_claude_id = None
                if not is_agy and not resume_id:
                    new_claude_id = str(uuid.uuid4())

                try:
                    cmd, display_cmd = build_step_command(
                        model_id,
                        effective_prompt,
                        agy_exe,
                        claude_exe,
                        effort=step_effort,
                        resume_session_id=resume_id,
                        new_session_id=new_claude_id,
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
                step_text = ""
                exit_code = 0
                step_err: Optional[str] = None
                captured_sess: Optional[str] = None

                async for ev in self._execute_cli_step(
                    step_id=step_id,
                    model_id=model_id,
                    cmd=cmd,
                    cwd_path=cwd_path,
                    state=state,
                    is_agy_stream=is_agy,
                ):
                    if ev["type"] == "_internal_step_result":
                        step_text = ev["text"]
                        exit_code = ev["exit_code"]
                        step_err = ev["error"]
                        captured_sess = ev.get("session_id")
                    else:
                        yield ev

                # If resuming an expired CLI session failed (not quota), retry fresh once
                if (
                    resume_id
                    and exit_code != 0
                    and not state.cancelled
                    and not is_quota_error(step_text or step_err or "")
                ):
                    if is_agy:
                        current_agy_session = None
                    else:
                        current_claude_session = None
                        new_claude_id = str(uuid.uuid4())
                    fresh_cmd, _ = build_step_command(
                        model_id,
                        effective_prompt,
                        agy_exe,
                        claude_exe,
                        effort=step_effort,
                        resume_session_id=None,
                        new_session_id=new_claude_id,
                    )
                    async for ev in self._execute_cli_step(
                        step_id=step_id,
                        model_id=model_id,
                        cmd=fresh_cmd,
                        cwd_path=cwd_path,
                        state=state,
                        is_agy_stream=is_agy,
                    ):
                        if ev["type"] == "_internal_step_result":
                            step_text = ev["text"]
                            exit_code = ev["exit_code"]
                            step_err = ev["error"]
                            captured_sess = ev.get("session_id")
                        else:
                            yield ev

                if exit_code == 0:
                    if is_agy and captured_sess:
                        current_agy_session = captured_sess
                    elif not is_agy:
                        current_claude_session = resume_id or new_claude_id

                duration_ms = int((time.monotonic() - t0) * 1000)

                if state.cancelled:
                    step["status"] = "cancelled"
                    yield {"type": "cancelled", "message": "Orchestration interrompue."}
                    return

                # Record live quota status for sidebar display
                if exit_code == 0:
                    self.quotas.record_ok(model_id)
                elif is_quota_error(step_text or step_err or ""):
                    q_entry = self.quotas.record_limit(model_id, step_text or step_err or "")
                    yield {
                        "type": "quota_update",
                        "model": model_id,
                        "quota": q_entry,
                        "quotas": self.quotas.snapshot(),
                    }

                # Fallback 1 (auto modes ONLY): Claude Opus hit quota -> fall back to Gemini 4 Neon (high)
                if (
                    not is_strict
                    and exit_code != 0
                    and model_id == "claude-opus-5.5"
                    and is_quota_error(step_text or step_err or "")
                    and agy_exe
                ):
                    yield {
                        "type": "status",
                        "model": "gemini-4-neon",
                        "model_label": MODEL_PROFILES["gemini-4-neon"]["label"],
                        "message": "Quota Claude Opus atteint — bascule automatique vers Gemini 4 Neon (effort high)…",
                    }
                    if "gemini-4-neon" not in models_used:
                        models_used.append("gemini-4-neon")

                    fb_cmd, fb_display = build_step_command(
                        "gemini-4-neon",
                        effective_prompt,
                        agy_exe,
                        claude_exe,
                        effort="high",
                    )
                    step["model"] = "gemini-4-neon"
                    step["model_label"] = "Gemini 4 Neon (fallback)"
                    step["escalated"] = True

                    yield {
                        "type": "step_start",
                        "step_id": step_id,
                        "title": f"{step['title']} (fallback Neon high)",
                        "complexity": "complex",
                        "model": "gemini-4-neon",
                        "model_label": MODEL_PROFILES["gemini-4-neon"]["label"],
                        "cli": "agy",
                        "command": fb_display,
                        "escalated": True,
                    }

                    t0 = time.monotonic()
                    async for ev in self._execute_cli_step(
                        step_id=step_id,
                        model_id="gemini-4-neon",
                        cmd=fb_cmd,
                        cwd_path=cwd_path,
                        state=state,
                        is_agy_stream=True,
                    ):
                        if ev["type"] == "_internal_step_result":
                            step_text = ev["text"]
                            exit_code = ev["exit_code"]
                            step_err = ev["error"]
                        else:
                            yield ev
                    duration_ms = int((time.monotonic() - t0) * 1000)

                # Fallback 2 (auto modes ONLY): Neon normal step failed -> auto-escalate to Claude Opus 5.5
                elif (
                    not is_strict
                    and exit_code != 0
                    and auto_escalate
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
                        f"Sortie / erreur précédente :\n{(step_text or step_err or '')[-1500:]}\n\n"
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

                    t0 = time.monotonic()
                    async for ev in self._execute_cli_step(
                        step_id=step_id,
                        model_id="claude-opus-5.5",
                        cmd=esc_cmd,
                        cwd_path=cwd_path,
                        state=state,
                        is_agy_stream=False,
                    ):
                        if ev["type"] == "_internal_step_result":
                            step_text = ev["text"]
                            exit_code = ev["exit_code"]
                            step_err = ev["error"]
                        else:
                            yield ev
                    duration_ms = int((time.monotonic() - t0) * 1000)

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
                "quotas": self.quotas.snapshot(),
                "sessions": {
                    "agy": current_agy_session,
                    "claude": current_claude_session,
                },
            }
        finally:
            self._active_runs.pop(run_id, None)
