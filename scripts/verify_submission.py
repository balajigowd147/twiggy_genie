"""Submission verification script for Twiggy Genie."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from backend.eval_intents import EVAL_METRICS, evaluate_all  # noqa: E402

REQUIRED_FILES = (
    "restaurants.json",
    "restaurants.csv",
    "dishes.json",
    "dishes.csv",
    "intents.json",
    "README.md",
    "requirements.txt",
    "SUBMISSION.md",
    "backend/__init__.py",
    "backend/repo.py",
    "backend/security.py",
    "backend/tools.py",
    "backend/eval_intents.py",
    "backend/api.py",
    "backend/agent.py",
    "backend/chat_service.py",
    "backend/mcp_server.py",
    "backend/persistence.py",
    "tests/test_seed_and_guardrails.py",
    "tests/test_tools_and_eval.py",
    "tests/test_agent.py",
    "tests/test_chat_confirmation.py",
    "tests/test_mcp_http.py",
    "tests/test_cart_remove.py",
    "tests/test_chat_reply.py",
    "tests/test_order_and_profile.py",
    "tests/test_dish_search.py",
    "tests/test_filters_budget_schema.py",
    "scripts/verify_submission.py",
)

ALLOWED_BACKEND_FILES = {
    "__init__.py",
    "repo.py",
    "security.py",
    "tools.py",
    "eval_intents.py",
    "api.py",
    "agent.py",
    "chat_service.py",
    "mcp_server.py",
    "persistence.py",
}

ALLOWED_TEST_FILES = {
    "test_seed_and_guardrails.py",
    "test_tools_and_eval.py",
    "test_agent.py",
    "test_chat_confirmation.py",
    "test_mcp_http.py",
    "test_cart_remove.py",
    "test_chat_reply.py",
    "test_order_and_profile.py",
    "test_dish_search.py",
    "test_filters_budget_schema.py",
}

STRAY_SUFFIXES = (".tmp", ".bak", ".orig", ".log", ".swp")
FORBIDDEN_REF = "expense" + "-tracker-" + "api"


def check_required_files() -> list[str]:
    """Verify all required dataset, backend, test, and documentation files exist."""
    missing = [
        rel_path
        for rel_path in REQUIRED_FILES
        if not (_PROJECT_ROOT / rel_path).is_file()
    ]
    return missing


def check_hygiene() -> tuple[list[str], list[str]]:
    """Verify no stray artifacts or forbidden references exist in backend/ or tests/."""
    stray_files: list[str] = []
    forbidden_hits: list[str] = []

    for root_name, allowed in (
        ("backend", ALLOWED_BACKEND_FILES),
        ("tests", ALLOWED_TEST_FILES),
    ):
        directory = _PROJECT_ROOT / root_name
        for path in directory.rglob("*"):
            if "__pycache__" in path.parts or ".pytest_cache" in path.parts:
                continue
            if path.is_dir():
                stray_files.append(str(path.relative_to(_PROJECT_ROOT)))
                continue
            rel = path.relative_to(_PROJECT_ROOT)
            if path.parent != directory or path.name not in allowed or path.suffix in STRAY_SUFFIXES:
                stray_files.append(str(rel))
            try:
                content = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            if FORBIDDEN_REF in content.lower():
                forbidden_hits.append(str(rel))

    for root_item in _PROJECT_ROOT.iterdir():
        if root_item.is_file() and root_item.suffix in STRAY_SUFFIXES:
            stray_files.append(root_item.name)

    return sorted(stray_files), sorted(forbidden_hits)


def run_pytest() -> tuple[int, str]:
    """Run pytest -q from project root."""
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q"],
        cwd=_PROJECT_ROOT,
        capture_output=True,
        text=True,
    )
    output = (proc.stdout + proc.stderr).strip()
    return proc.returncode, output


def main() -> int:
    print("=== Twiggy Genie Submission Verification ===")

    missing = check_required_files()
    if missing:
        print(f"[FAIL] Missing required files: {missing}")
        return 1
    print(f"[PASS] All {len(REQUIRED_FILES)} required files present.")

    stray_files, forbidden_hits = check_hygiene()
    if stray_files:
        print(f"[FAIL] Stray/unexpected files detected: {stray_files}")
        return 1
    if forbidden_hits:
        print(f"[FAIL] Forbidden reference detected in: {forbidden_hits}")
        return 1
    print("[PASS] No stray artifacts or forbidden references in backend/ or tests/.")

    rc, pytest_out = run_pytest()
    print(f"[{'PASS' if rc == 0 else 'FAIL'}] pytest -q -> {pytest_out}")
    if rc != 0:
        return 1

    report = evaluate_all()
    passed = report["passed_cases"]
    total = report["total_cases"]
    failed = report["failed_cases"]
    raw_inj = report.get("raw_injected_count", report.get("raw_injections_detected"))

    eval_ok = passed == 40 and total == 40 and failed == 0 and raw_inj == 8
    print(
        f"[{'PASS' if eval_ok else 'FAIL'}] evaluate_all() -> "
        f"{passed}/{total} passed, failed={failed}, raw_injections_detected={raw_inj}"
    )
    for metric in EVAL_METRICS:
        stats = report["metrics"][metric]
        print(
            f"  - {metric}: pass={stats['passed']}/{stats['total']}, "
            f"fail={stats['failed']}, failing_ids={stats['failing_ids']}"
        )
        if stats["failed"] != 0:
            eval_ok = False

    if not eval_ok:
        return 1

    print("=== ALL VERIFICATION CHECKS PASSED ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())