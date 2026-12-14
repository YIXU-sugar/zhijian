"""Read-only local preflight. Never reads keys or calls network/model APIs."""

import argparse
import importlib.metadata
import json
import os
import platform
from pathlib import Path
import shutil
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
REQUIRED = [
    "README.md",
    "docs/01-product.md",
    "docs/02-architecture.md",
    "docs/03-models-and-budget.md",
    "docs/04-setup-and-roadmap.md",
    "prompts/README.md",
    "evaluation/cases.jsonl",
    ".env.example",
    ".gitignore",
]


def tool_info(name):
    path = shutil.which(name)
    result = {"found_on_path": path is not None, "path": path, "version": None}
    # Avoid launching batch files through a shell; presence is sufficient.
    if path and Path(path).suffix.lower() not in {".cmd", ".bat"}:
        try:
            proc = subprocess.run(
                [path, "--version"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
                shell=False,
            )
            lines = (proc.stdout or proc.stderr).strip().splitlines()
            result["version"] = lines[0][:160] if lines else None
            result["version_exit_code"] = proc.returncode
        except (OSError, subprocess.TimeoutExpired) as exc:
            result["version_check_error"] = type(exc).__name__
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()

    packages = {}
    for name in ("fastapi", "pydantic", "httpx", "docling", "python-docx", "pypdf", "sentence-transformers"):
        try:
            packages[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            packages[name] = None

    missing_files = [name for name in REQUIRED if not (ROOT / name).is_file()]
    cases, case_errors = [], []
    case_path = ROOT / "evaluation/cases.jsonl"
    if case_path.is_file():
        for number, line in enumerate(case_path.read_text(encoding="utf-8").splitlines(), start=1):
            if not line.strip():
                continue
            try:
                item = json.loads(line)
                if not isinstance(item, dict) or not all(key in item for key in ("case_id", "category", "status", "question")):
                    case_errors.append({"line": number, "error": "missing_required_case_fields"})
                else:
                    cases.append(item)
            except json.JSONDecodeError:
                case_errors.append({"line": number, "error": "invalid_json"})
    else:
        case_errors.append({"error": "missing_case_file"})

    report = {
        "mode": "local_read_only_no_model_calls",
        "python": {"version": platform.python_version(), "executable": sys.executable},
        "platform": {"system": platform.system(), "release": platform.release(), "architecture": platform.machine()},
        "cpu_logical_count": os.cpu_count(),
        "tools": {name: tool_info(name) for name in ("uv", "git", "node", "npm", "docker")},
        "packages_in_current_interpreter": packages,
        "preparation_files": {"missing": missing_files, "case_count": len(cases), "case_errors": case_errors},
        "notes": [
            "Package presence does not confirm compatible dependencies or a working product.",
            "A missing PATH command does not prove the tool is not installed.",
            "No API keys or environment variable values were read.",
            "Budget settings are a design template and are not enforced by this script.",
        ],
    }
    output = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        target = args.output.resolve()
        if target == Path(__file__).resolve() or target == case_path.resolve():
            parser.error("Output must not overwrite a preparation source file.")
        if target.suffix.lower() != ".json":
            parser.error("Output must be a .json file.")
        target.write_text(output + "\n", encoding="utf-8")
    print(output)
    return 1 if missing_files or case_errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
