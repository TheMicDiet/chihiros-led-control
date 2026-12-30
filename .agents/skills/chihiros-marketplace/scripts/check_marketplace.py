#!/usr/bin/env python3
"""Deterministic local (and optional read-only GitHub) checks for Chihiros Marketplace alignment."""

from __future__ import annotations

import argparse
import ast
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[4]
COMPONENT = REPO_ROOT / "custom_components" / "chihiros"
FRONTEND_SRC = REPO_ROOT / "frontend" / "src"
CARD_BUNDLE = COMPONENT / "www" / "chihiros-card.js"
VALIDATION_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "validation.yaml"
RELEASE_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "release.yaml"

HA_PROVIDED_REQUIREMENTS = {"bleak-retry-connector"}
REQUIRED_BRAND_ASSETS = ("icon.png", "icon@2x.png", "logo.png", "logo@2x.png")
REQUIRED_MANIFEST_KEYS = (
    "domain",
    "name",
    "categories",
    "codeowners",
    "documentation",
    "issue_tracker",
    "iot_class",
    "version",
)
ALLOWED_BUNDLE_URLS = {"https://github.com/TheMicDiet/chihiros-led-control"}
FORBIDDEN_FRONTEND_PATTERNS = (
    r"\bunsafeHTML\b",
    r"\binnerHTML\b",
    r"\bouterHTML\b",
    r"\beval\s*\(",
    r"\bnew\s+Function\s*\(",
    r"\bpostMessage\s*\(",
)
SERVICE_CALL_RE = re.compile(r"(?:call|submitEdit)\([^;\n]*['\"]chihiros['\"]\s*,\s*['\"]([a-z0-9_]+)['\"]")
BLOCKING_CALL_SUBSTRINGS = (
    ".read_text",
    ".read_bytes",
    ".write_text",
    ".write_bytes",
    "requests.",
    "urllib.",
    "time.sleep",
)


class Report:
    """Collect pass, warn, fail, and skip findings."""

    def __init__(self) -> None:
        """Initialize empty finding lists."""
        self.failures: list[str] = []
        self.warnings: list[str] = []
        self.skipped: list[str] = []
        self.passes: list[str] = []

    def ok(self, msg: str) -> None:
        """Record a passing check."""
        self.passes.append(msg)

    def warn(self, msg: str) -> None:
        """Record a non-blocking warning."""
        self.warnings.append(msg)

    def fail(self, msg: str) -> None:
        """Record a failing check."""
        self.failures.append(msg)

    def skip(self, msg: str) -> None:
        """Record an unverified check."""
        self.skipped.append(msg)

    def print_summary(self) -> int:
        """Print all findings and return an exit code."""
        for msg in self.passes:
            print(f"[PASS] {msg}")
        for msg in self.warnings:
            print(f"[WARN] {msg}")
        for msg in self.skipped:
            print(f"[SKIP] {msg}")
        for msg in self.failures:
            print(f"[FAIL] {msg}")
        print(
            f"\nSummary: {len(self.passes)} passed, {len(self.warnings)} warnings, "
            f"{len(self.skipped)} skipped, {len(self.failures)} failed."
        )
        return 1 if self.failures else 0


def _load_json(path: Path, report: Report) -> dict[str, Any] | None:
    if not path.is_file():
        report.fail(f"Missing required file: {path.relative_to(REPO_ROOT)}")
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as err:
        report.fail(f"Invalid JSON in {path.relative_to(REPO_ROOT)}: {err}")
        return None
    if not isinstance(data, dict):
        report.fail(f"Expected JSON object in {path.relative_to(REPO_ROOT)}")
        return None
    return data


def _req_name(req: str) -> str:
    return re.split(r"\s*(?:\[|<|>|=|!|~|;)", req, maxsplit=1)[0].lower().replace("_", "-")


def check_hacs_json(report: Report) -> None:
    """Validate hacs.json structure and HA floor format."""
    data = _load_json(REPO_ROOT / "hacs.json", report)
    if data is None:
        return
    if data.get("content_in_root") is not False:
        report.fail("hacs.json: content_in_root must be false")
    else:
        report.ok("hacs.json: content_in_root is false")
    ha_floor = data.get("homeassistant")
    if isinstance(ha_floor, str) and re.fullmatch(r"\d{4}\.\d{1,2}\.\d+", ha_floor):
        report.ok(f"hacs.json: homeassistant floor format valid ({ha_floor})")
    else:
        report.fail(f"hacs.json: invalid or missing homeassistant floor ({ha_floor!r})")
    if not isinstance(data.get("name"), str) or not data["name"].strip():
        report.fail("hacs.json: name must be a non-empty string")


def check_manifest(report: Report) -> dict[str, Any] | None:
    """Validate manifest.json Marketplace metadata, requirements, and Bluetooth matchers."""
    data = _load_json(COMPONENT / "manifest.json", report)
    if data is None:
        return None
    missing = [key for key in REQUIRED_MANIFEST_KEYS if not data.get(key)]
    if missing:
        report.fail(f"manifest.json: missing or empty keys: {', '.join(missing)}")
    else:
        report.ok("manifest.json: required Marketplace keys present")
    for url_key in ("documentation", "issue_tracker"):
        val = data.get(url_key)
        if not (isinstance(val, str) and val.startswith("https://")):
            report.fail(f"manifest.json: {url_key} must start with https:// ({val!r})")
    owners = data.get("codeowners")
    if not isinstance(owners, list) or not all(isinstance(o, str) and o.startswith("@") for o in owners):
        report.fail("manifest.json: codeowners must be a list of @handles")
    cats = data.get("categories")
    if not isinstance(cats, list) or not all(isinstance(c, str) and c.strip() for c in cats):
        report.fail("manifest.json: categories must be a non-empty list of strings")
    dupes = sorted({_req_name(r) for r in data.get("requirements", [])} & HA_PROVIDED_REQUIREMENTS)
    if dupes:
        report.fail(f"manifest.json: duplicates HA-provided requirements: {', '.join(dupes)}")
    else:
        report.ok("manifest.json: no HA-provided duplicate requirements")
    short = [
        m.get("local_name")
        for m in data.get("bluetooth", [])
        if isinstance(m, dict) and "local_name" in m and len(str(m["local_name"]).removesuffix("*")) < 3
    ]
    if short:
        report.fail(f"manifest.json: bluetooth local_name matchers shorter than 3 chars: {short}")
    else:
        report.ok("manifest.json: all bluetooth local_name matchers have >= 3 literal chars")
    return data


def check_packaging(report: Report) -> None:
    """Verify license, no strings.json, brand assets, library directory, and card bundle."""
    if (REPO_ROOT / "LICENSE").is_file():
        report.ok("Root LICENSE exists")
    else:
        report.fail("Missing root LICENSE file")
    if (COMPONENT / "strings.json").exists():
        report.fail("custom_components/chihiros/strings.json exists (repo uses translations/en.json directly)")
    else:
        report.ok("No strings.json (matches repo translations/en.json convention)")
    brand_dir = COMPONENT / "brand"
    missing_assets = [name for name in REQUIRED_BRAND_ASSETS if not (brand_dir / name).is_file()]
    if missing_assets:
        report.fail(f"Missing brand assets in custom_components/chihiros/brand/: {', '.join(missing_assets)}")
    else:
        report.ok("All 4 brand assets present")
    if (COMPONENT / "lib" / "chihiros_led_control").is_dir():
        report.ok("Self-contained BLE library directory present")
    else:
        report.fail("Missing custom_components/chihiros/lib/chihiros_led_control/")
    if CARD_BUNDLE.is_file():
        report.ok("Bundled dashboard card exists")
    else:
        report.fail("Missing custom_components/chihiros/www/chihiros-card.js")


def check_workflows(report: Report) -> None:
    """Verify HA Validation and Release workflow invariants."""
    if not VALIDATION_WORKFLOW.is_file():
        report.fail("Missing .github/workflows/validation.yaml")
        return
    text = VALIDATION_WORKFLOW.read_text(encoding="utf-8")
    has_hacs = "hacs/action@" in text and "category: integration" in text
    has_hassfest = "home-assistant/actions/hassfest@" in text
    if has_hacs and has_hassfest:
        report.ok("validation.yaml runs hacs/action (integration) and hassfest")
    else:
        report.fail("validation.yaml missing hacs/action (category: integration) or hassfest")
    ignore_lines = [i for i, line in enumerate(text.splitlines(), 1) if re.match(r"^\s*ignore\s*:", line)]
    if ignore_lines:
        report.fail(f"validation.yaml sets ignore: on line(s) {ignore_lines} (not accepted by Marketplace)")
    else:
        report.ok("validation.yaml has no ignore: overrides")
    if not re.search(r"^\s*schedule\s*:", text, re.MULTILINE):
        report.warn("validation.yaml has no nightly schedule trigger (recommended by Marketplace validation docs)")
    if RELEASE_WORKFLOW.is_file() and "manifest.json" in RELEASE_WORKFLOW.read_text(encoding="utf-8"):
        report.ok("release.yaml derives release tag from manifest.json")
    else:
        report.fail("release.yaml missing or does not read version from manifest.json")


def _services_yaml_names() -> set[str]:
    text = (COMPONENT / "services.yaml").read_text(encoding="utf-8")
    return set(re.findall(r"^([a-z0-9_]+):$", text, re.MULTILINE))


def _scan_frontend_file(
    path: Path,
    defined_services: set[str],
    en_exceptions: set[str],
) -> tuple[list[str], list[str], list[str]]:
    content = path.read_text(encoding="utf-8")
    rel = path.relative_to(REPO_ROOT)
    sinks = [
        f"{rel}:{content.count(chr(10), 0, m.start()) + 1} ({m.group(0)})"
        for pattern in FORBIDDEN_FRONTEND_PATTERNS
        for m in re.finditer(pattern, content)
    ]
    services = [
        f"{rel}:{content.count(chr(10), 0, m.start()) + 1} (chihiros.{m.group(1)})"
        for pattern in (r"['\"]chihiros\.([a-z0-9_]+)['\"]", SERVICE_CALL_RE)
        for m in re.finditer(pattern, content)
        if m.group(1) not in defined_services
    ]
    exceptions = [
        f"{rel}:{content.count(chr(10), 0, m.start()) + 1} ({m.group(1)})"
        for m in re.finditer(r"translation_key\s*===\s*['\"]([a-z0-9_]+)['\"]", content)
        if m.group(1) not in en_exceptions
    ]
    return sinks, services, exceptions


def check_frontend_safety_and_parity(report: Report) -> None:
    """Check Lit safety sinks, frontend service/exception parity, and bundle URLs."""
    defined_services = _services_yaml_names()
    en_data = _load_json(COMPONENT / "translations" / "en.json", report) or {}
    en_exceptions = set(en_data.get("exceptions", {}))
    bad_sinks: list[str] = []
    unknown_services: list[str] = []
    unknown_exceptions: list[str] = []
    for path in sorted(FRONTEND_SRC.rglob("*.ts")):
        sinks, services, exceptions = _scan_frontend_file(path, defined_services, en_exceptions)
        bad_sinks.extend(sinks)
        unknown_services.extend(services)
        unknown_exceptions.extend(exceptions)
    report.fail(f"Forbidden DOM/eval sink(s) in frontend/src/: {', '.join(bad_sinks)}") if bad_sinks else report.ok(
        "frontend/src/ has no unsafeHTML/innerHTML/outerHTML/eval/Function/postMessage sinks"
    )
    report.fail(
        f"frontend/src/ calls undefined chihiros service(s): {', '.join(unknown_services)}"
    ) if unknown_services else report.ok("All chihiros service calls in frontend/src/ exist in services.yaml")
    report.fail(
        f"frontend/src/ checks unknown translation_key(s): {', '.join(unknown_exceptions)}"
    ) if unknown_exceptions else report.ok(
        "All chihiros translation_key checks in frontend/src/ exist in translations/en.json"
    )
    if CARD_BUNDLE.is_file():
        urls = set(re.findall(r"https?://[^\s\"'`<>\\)]+", CARD_BUNDLE.read_text(encoding="utf-8")))
        unexpected = sorted(urls - ALLOWED_BUNDLE_URLS)
        if unexpected:
            report.fail(f"Unexpected external URL(s) in chihiros-card.js: {', '.join(unexpected)}")
        else:
            report.ok("chihiros-card.js contains no unexpected external URLs")


def _check_unauthenticated_views(path: Path, tree: ast.AST, bad: list[str]) -> None:
    rel = path.relative_to(REPO_ROOT)
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        for stmt in node.body:
            if not isinstance(stmt, ast.Assign):
                continue
            targets = [t.id for t in stmt.targets if isinstance(t, ast.Name)]
            if "requires_auth" in targets and isinstance(stmt.value, ast.Constant) and stmt.value.value is False:
                if not (path.name == "frontend.py" and node.name == "ChihirosCardAsset"):
                    bad.append(f"{rel}:{stmt.lineno} ({node.name})")


def _check_blocking_async_calls(path: Path, tree: ast.AST, bad: list[str]) -> None:
    rel = path.relative_to(REPO_ROOT)
    for node in ast.walk(tree):
        if not isinstance(node, ast.AsyncFunctionDef):
            continue
        for sub in ast.walk(node):
            if not isinstance(sub, ast.Call):
                continue
            name = ast.unparse(sub.func)
            if name == "open" or any(tok in name for tok in BLOCKING_CALL_SUBSTRINGS):
                bad.append(f"{rel}:{sub.lineno} ({node.name}: {name})")


def check_ha_python_guards(report: Report) -> None:
    """Check auth-exempt views, obvious async blocking I/O, fake-device opt-in, and WS fail-closed behavior."""
    bad_views: list[str] = []
    bad_io: list[str] = []
    for path in sorted(COMPONENT.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
        _check_unauthenticated_views(path, tree, bad_views)
        _check_blocking_async_calls(path, tree, bad_io)
    if bad_views:
        report.fail(f"Unexpected requires_auth = False view(s): {', '.join(bad_views)}")
    else:
        report.ok("Only ChihirosCardAsset sets requires_auth = False")
    if bad_io:
        report.fail(f"Potential blocking I/O inside async def: {', '.join(bad_io)}")
    else:
        report.ok("No obvious blocking I/O inside async functions in custom_components/chihiros/*.py")

    fake_init = (COMPONENT / "fake" / "__init__.py").read_text(encoding="utf-8")
    if 'os.environ.get(FAKE_DEVICES_ENV, "")' in fake_init:
        report.ok("CHIHIROS_FAKE_DEVICES defaults to disabled")
    else:
        report.fail("Could not verify CHIHIROS_FAKE_DEVICES defaults to disabled in fake/__init__.py")

    frontend_py = (COMPONENT / "frontend.py").read_text(encoding="utf-8")
    if 'connection.send_error(msg["id"], "not_found"' in frontend_py:
        report.ok("ws_device_entities fails closed with not_found")
    else:
        report.fail("ws_device_entities missing not_found fail-closed error response")


def _run(cmd: list[str]) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(cmd, cwd=REPO_ROOT, text=True, capture_output=True, check=False)
    except OSError:
        return None


def check_local_tag(manifest: dict[str, Any] | None, report: Report) -> None:
    """Compare latest local v* tag against manifest.json version."""
    if not manifest:
        return
    expected = f"v{manifest.get('version')}"
    proc = _run(["git", "tag", "--sort=-v:refname"])
    if proc is None or proc.returncode != 0:
        report.skip("Could not inspect local git tags")
        return
    tags = [t for t in proc.stdout.splitlines() if t.startswith("v")]
    if not tags:
        report.skip("No local v* git tags found")
        return
    if tags[0] == expected:
        report.ok(f"Latest local tag matches manifest version ({expected})")
    else:
        report.warn(
            f"Latest local tag is {tags[0]}, manifest.json is {manifest.get('version')} "
            f"(expected {expected} for release)"
        )


def check_github(manifest: dict[str, Any] | None, report: Report) -> None:
    """Run read-only GitHub checks via gh for repo metadata, release tag, and HA Validation run."""
    if not manifest:
        return
    repo_proc = _run(
        [
            "gh",
            "repo",
            "view",
            "--json",
            "visibility,isArchived,licenseInfo,description,repositoryTopics,hasIssuesEnabled",
        ]
    )
    if repo_proc is None or repo_proc.returncode != 0:
        report.skip("GitHub metadata unverified (gh unavailable, offline, or unauthenticated)")
        return
    repo = json.loads(repo_proc.stdout)
    issues = [
        name
        for name, ok in (
            ("public", repo.get("visibility") == "PUBLIC"),
            ("not archived", not repo.get("isArchived")),
            ("license", bool(repo.get("licenseInfo"))),
            ("description", bool((repo.get("description") or "").strip())),
            ("topics", bool(repo.get("repositoryTopics"))),
            ("issues enabled", bool(repo.get("hasIssuesEnabled"))),
        )
        if not ok
    ]
    if issues:
        report.fail(f"GitHub repo metadata missing/invalid: {', '.join(issues)}")
    else:
        report.ok("GitHub repo metadata satisfies Marketplace prerequisites")

    expected = f"v{manifest.get('version')}"
    rel_proc = _run(["gh", "release", "view", "--json", "tagName,isDraft,isPrerelease,targetCommitish"])
    if rel_proc is None or rel_proc.returncode != 0:
        report.warn(f"Could not inspect latest GitHub release (expected {expected})")
        return
    rel = json.loads(rel_proc.stdout)
    if rel.get("isDraft") or rel.get("isPrerelease") or rel.get("tagName") != expected:
        report.fail(
            f"Latest GitHub release mismatch: tag={rel.get('tagName')}, draft={rel.get('isDraft')}, "
            f"prerelease={rel.get('isPrerelease')} (expected stable {expected})"
        )
    else:
        report.ok(f"Latest GitHub release is stable {expected}")

    commit_proc = _run(["git", "rev-list", "-n", "1", expected])
    if commit_proc is None or commit_proc.returncode != 0:
        report.skip(f"Could not resolve commit for tag {expected}")
        return
    sha = commit_proc.stdout.strip()
    run_proc = _run(
        [
            "gh",
            "run",
            "list",
            "--workflow=HA Validation",
            "--event=push",
            "--branch=main",
            "--commit",
            sha,
            "--json",
            "conclusion,url",
        ]
    )
    if run_proc is None or run_proc.returncode != 0:
        report.skip(f"Could not query HA Validation run for {sha[:7]}")
        return
    runs = json.loads(run_proc.stdout)
    if any(r.get("conclusion") == "success" for r in runs):
        report.ok(f"HA Validation push run passed on main for {expected} ({sha[:7]})")
    else:
        report.fail(f"No passing HA Validation push run on main for {expected} ({sha[:7]})")


def main() -> int:
    """Parse arguments and run Marketplace checks."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--github",
        action="store_true",
        help="Also verify GitHub repo, release, and HA Validation run via gh",
    )
    args = parser.parse_args()

    report = Report()
    check_hacs_json(report)
    manifest = check_manifest(report)
    check_packaging(report)
    check_workflows(report)
    check_frontend_safety_and_parity(report)
    check_ha_python_guards(report)
    check_local_tag(manifest, report)
    if args.github:
        check_github(manifest, report)
    return report.print_summary()


if __name__ == "__main__":
    sys.exit(main())
