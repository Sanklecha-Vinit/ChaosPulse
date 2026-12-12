"""AI Root-Cause & Self-Healing Agent for ChaosPulse failure artifacts."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import difflib
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
from typing import Any, Optional

import requests

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_FAILURES_DIR = REPO_ROOT / "artifacts" / "failures"
DEFAULT_PATCHES_DIR = REPO_ROOT / "artifacts" / "patches"
DEFAULT_REPORT_PATH = REPO_ROOT / "artifacts" / "healer_report.json"

INTERACTIVE_TAGS = {"button", "input", "a", "select", "textarea"}
STOP_TOKENS = {"old", "new", "broken", "the", "and", "for", "with", "test", "page"}


class _DOMInteractiveParser(HTMLParser):
    """Extract interactive HTML elements and their attributes/text."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.elements: list[dict[str, Any]] = []
        self._stack: list[dict[str, Any]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        tag_lower = tag.lower()
        is_interactive = (
            tag_lower in INTERACTIVE_TAGS or attr_map.get("role", "").lower() == "button"
        )
        entry = {
            "tag": tag_lower,
            "attrs": attr_map,
            "text_parts": [],
            "is_interactive": is_interactive,
        }
        self._stack.append(entry)
        if tag_lower in {"input"} and is_interactive:
            self.elements.append(
                {
                    "tag": tag_lower,
                    "attrs": attr_map,
                    "text": "",
                }
            )

    def handle_data(self, data: str) -> None:
        if self._stack:
            stripped = data.strip()
            if stripped:
                self._stack[-1]["text_parts"].append(stripped)

    def handle_endtag(self, tag: str) -> None:
        if not self._stack:
            return
        entry = self._stack.pop()
        if entry["is_interactive"] and entry["tag"] != "input":
            self.elements.append(
                {
                    "tag": entry["tag"],
                    "attrs": entry["attrs"],
                    "text": " ".join(entry["text_parts"]).strip(),
                }
            )


def _tokenize(text: str) -> set[str]:
    raw_tokens = re.findall(r"[a-zA-Z0-9]+", text.lower())
    return {tok for tok in raw_tokens if len(tok) > 1 and tok not in STOP_TOKENS}


def _extract_broken_selector(traceback_text: str, exception_message: str = "") -> Optional[str]:
    """Extract the failing Playwright selector, prioritizing Playwright's call log."""
    search_targets = [exception_message, traceback_text] if exception_message else [traceback_text]

    # 1. Highest priority: Playwright's explicit Call log line ("waiting for locator(...)")
    for text in search_targets:
        match = re.search(r'waiting for locator\(\s*["\']([^"\']+)["\']\s*\)', text)
        if match:
            return match.group(1)

    # 2. Next priority: querySelector or locator() inside exception_message alone
    if exception_message:
        for pattern in (
            r'locator\(\s*["\']([^"\']+)["\']\s*\)',
            r'querySelector\(\s*["\']([^"\']+)["\']\s*\)',
        ):
            match = re.search(pattern, exception_message)
            if match:
                return match.group(1)

    # 3. Fallback: last locator() call in traceback (ignoring dynamic variable names like filter_selector)
    matches = re.findall(r'locator\(\s*["\']([^"\']+)["\']\s*\)', traceback_text)
    if matches:
        return matches[-1]

    match = re.search(r'querySelector\(\s*["\']([^"\']+)["\']\s*\)', traceback_text)
    if match:
        return match.group(1)
    return None


def _extract_test_file_from_traceback(traceback_text: str) -> Optional[Path]:
    for match in re.finditer(r'([^\s"\']+\.py):(\d+):', traceback_text):
        candidate = Path(match.group(1))
        if not candidate.is_absolute():
            candidate = REPO_ROOT / candidate
        if candidate.exists():
            return candidate
    return None


def _build_playwright_locator(element: dict[str, Any]) -> str:
    attrs = element["attrs"]
    tag = element["tag"]
    text = element.get("text", "")
    if attrs.get("data-testid"):
        return f'[data-testid="{attrs["data-testid"]}"]'
    if attrs.get("id"):
        return f'#{attrs["id"]}'
    if attrs.get("aria-label"):
        return f'[aria-label="{attrs["aria-label"]}"]'
    if attrs.get("name"):
        return f'{tag}[name="{attrs["name"]}"]'
    if text:
        return f'{tag}:has-text("{text}")'
    if attrs.get("class"):
        first_cls = attrs["class"].split()[0]
        return f"{tag}.{first_cls}"
    return tag


def deterministic_dom_match(
    dom_html: str,
    broken_selector: str,
    test_name: str = "",
) -> tuple[Optional[str], float, str]:
    """Deterministically rank DOM elements to suggest a replacement Playwright locator."""
    parser = _DOMInteractiveParser()
    parser.feed(dom_html)
    if not parser.elements:
        return None, 0.0, "No interactive elements found in DOM snapshot."

    selector_lower = broken_selector.lower()
    query_tokens = _tokenize(broken_selector) | _tokenize(test_name)
    wants_button = any(tok in selector_lower for tok in ("btn", "button", "submit", "filter"))
    wants_input = any(tok in selector_lower for tok in ("input", "search", "box", "field"))

    best_score = -1.0
    best_locator: Optional[str] = None
    best_reason = ""

    for elem in parser.elements:
        attrs = elem["attrs"]
        tag = elem["tag"]
        text = elem.get("text", "")
        candidate_blob = " ".join(
            [
                tag,
                attrs.get("id", ""),
                attrs.get("data-testid", ""),
                attrs.get("class", ""),
                attrs.get("name", ""),
                attrs.get("type", ""),
                attrs.get("placeholder", ""),
                attrs.get("aria-label", ""),
                text,
            ]
        )
        candidate_tokens = _tokenize(candidate_blob)

        score = 0.0
        # Element intent alignment
        if wants_button and (
            tag == "button"
            or attrs.get("type", "").lower() == "submit"
            or attrs.get("role", "").lower() == "button"
        ):
            score += 3.0
        elif wants_button and tag == "input":
            score -= 1.0

        if wants_input and tag in {"input", "textarea"}:
            score += 3.0

        # Token overlap between broken selector / test intent and DOM element
        overlap = query_tokens & candidate_tokens
        score += len(overlap) * 1.6

        # Fuzzy sequence similarity against key identifiers
        best_seq = max(
            difflib.SequenceMatcher(None, selector_lower, candidate_part.lower()).ratio()
            for candidate_part in (
                attrs.get("data-testid", ""),
                attrs.get("id", ""),
                text,
                attrs.get("class", ""),
            )
            if candidate_part
        ) if any(
            [attrs.get("data-testid"), attrs.get("id"), text, attrs.get("class")]
        ) else 0.0
        score += best_seq * 2.0

        # Prefer resilient test hooks
        if attrs.get("data-testid"):
            score += 1.2
        elif attrs.get("id"):
            score += 0.9

        if score > best_score:
            best_score = score
            best_locator = _build_playwright_locator(elem)
            best_reason = (
                f"Matched <{tag}> element '{best_locator}' "
                f"(overlap={sorted(overlap)}, similarity={best_seq:.2f})."
            )

    confidence = round(min(0.99, max(0.35, best_score / 8.0)), 2)
    return best_locator, confidence, best_reason


def _classify_failure(
    traceback_text: str,
    meta: dict[str, Any],
    dom_html: str,
) -> tuple[str, str]:
    """Classify failure as 'Backend/Chaos Fault' or 'UI Selector Drift'."""
    tb_lower = traceback_text.lower()
    responses = meta.get("browser_responses") or []
    chaos_cfg = meta.get("chaos_config") or {}

    backend_status_hit = any(
        int(resp.get("status", 200)) >= 500 or int(resp.get("status", 200)) == 429
        for resp in responses
        if isinstance(resp, dict)
    )
    backend_traceback_hit = any(
        needle in tb_lower
        for needle in (
            "validationerror",
            "jsonschema",
            "chaospulse injected fault",
            "503",
            "429",
            "502",
            "httperror",
            "readtimeout",
            "connecttimeout",
            "connectionerror",
        )
    )

    if backend_traceback_hit or backend_status_hit:
        if "validationerror" in tb_lower or chaos_cfg.get("corrupt_schema"):
            return (
                "Backend/Chaos Fault",
                "API contract validation failed because the backend/proxy returned a corrupted JSON schema.",
            )
        return (
            "Backend/Chaos Fault",
            "Upstream or proxy returned HTTP 5xx/429 fault or timed out under injected chaos conditions.",
        )

    broken_selector = _extract_broken_selector(
        traceback_text, str(meta.get("exception_message") or "")
    )
    if broken_selector and dom_html:
        return (
            "UI Selector Drift",
            f"Playwright timed out waiting for selector '{broken_selector}', while the backend responded normally.",
        )

    if "timeout" in tb_lower and dom_html:
        return (
            "UI Selector Drift",
            "Playwright UI interaction timed out without upstream HTTP 5xx/429 errors.",
        )

    return (
        "Backend/Chaos Fault",
        "Failure traceback indicates a non-selector assertion or backend contract/availability error.",
    )


def _format_python_string_literal(value: str) -> str:
    """Choose safe Python string quoting for a selector replacement."""
    if '"' in value and "'" not in value:
        return f"'{value}'"
    if "'" in value and '"' not in value:
        return f'"{value}"'
    if '"' in value and "'" in value:
        escaped = value.replace('"', '\\"')
        return f'"{escaped}"'
    return f'"{value}"'


def generate_unified_diff(
    test_file: Path,
    broken_selector: str,
    suggested_selector: str,
) -> Optional[str]:
    """Generate a unified .diff replacing broken_selector with suggested_selector."""
    if not test_file.exists():
        return None

    original_text = test_file.read_text(encoding="utf-8")
    replacement_literal = _format_python_string_literal(suggested_selector)

    updated_text = original_text
    double_quoted = f'"{broken_selector}"'
    single_quoted = f"'{broken_selector}'"
    if double_quoted in updated_text:
        updated_text = updated_text.replace(double_quoted, replacement_literal, 1)
    elif single_quoted in updated_text:
        updated_text = updated_text.replace(single_quoted, replacement_literal, 1)
    elif broken_selector in updated_text:
        updated_text = updated_text.replace(broken_selector, suggested_selector, 1)
    else:
        return None

    if updated_text == original_text:
        return None

    try:
        rel_path = test_file.resolve().relative_to(REPO_ROOT.resolve()).as_posix()
    except ValueError:
        rel_path = test_file.name

    diff_lines = list(
        difflib.unified_diff(
            original_text.splitlines(keepends=True),
            updated_text.splitlines(keepends=True),
            fromfile=f"a/{rel_path}",
            tofile=f"b/{rel_path}",
            n=3,
        )
    )
    return "".join(diff_lines)


def _query_gemini_rest(
    api_key: str,
    traceback_text: str,
    broken_selector: str,
    dom_html: str,
) -> Optional[dict[str, Any]]:
    prompt = (
        "You are a Playwright test self-healing agent. Analyze this failure and return ONLY JSON "
        'with keys: "root_cause", "suggested_selector", "confidence".\n'
        f"Broken selector: {broken_selector}\n"
        f"Traceback:\n{traceback_text[:2000]}\n"
        f"DOM snapshot:\n{dom_html[:6000]}"
    )
    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"gemini-2.0-flash:generateContent?key={api_key}"
    )
    resp = requests.post(
        url,
        json={
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json"},
        },
        timeout=15,
    )
    resp.raise_for_status()
    data = resp.json()
    text = data["candidates"][0]["content"]["parts"][0]["text"]
    parsed = json.loads(text)
    if isinstance(parsed, dict) and parsed.get("suggested_selector"):
        return parsed
    return None


def _query_openai_rest(
    api_key: str,
    traceback_text: str,
    broken_selector: str,
    dom_html: str,
) -> Optional[dict[str, Any]]:
    prompt = (
        "You are a Playwright test self-healing agent. Return ONLY JSON with keys "
        '"root_cause", "suggested_selector", "confidence".\n'
        f"Broken selector: {broken_selector}\n"
        f"Traceback:\n{traceback_text[:2000]}\n"
        f"DOM snapshot:\n{dom_html[:6000]}"
    )
    resp = requests.post(
        "https://api.openai.com/v1/chat/completions",
        headers={"Authorization": f"Bearer {api_key}"},
        json={
            "model": "gpt-4o-mini",
            "response_format": {"type": "json_object"},
            "messages": [{"role": "user", "content": prompt}],
        },
        timeout=15,
    )
    resp.raise_for_status()
    content = resp.json()["choices"][0]["message"]["content"]
    parsed = json.loads(content)
    if isinstance(parsed, dict) and parsed.get("suggested_selector"):
        return parsed
    return None


def analyze_failure_dir(
    failure_dir: Path,
    patches_dir: Path = DEFAULT_PATCHES_DIR,
) -> dict[str, Any]:
    """Analyze a single failure artifact directory and return a structured report."""
    traceback_path = failure_dir / "traceback.txt"
    meta_path = failure_dir / "failure_meta.json"
    dom_path = failure_dir / "dom_snapshot.html"

    traceback_text = traceback_path.read_text(encoding="utf-8") if traceback_path.exists() else ""
    meta: dict[str, Any] = {}
    if meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            meta = {}
    dom_html = dom_path.read_text(encoding="utf-8") if dom_path.exists() else ""

    classification, root_cause = _classify_failure(traceback_text, meta, dom_html)
    test_name = meta.get("test_name") or failure_dir.name

    result: dict[str, Any] = {
        "failure_id": failure_dir.name,
        "test_name": test_name,
        "timestamp": meta.get("timestamp") or datetime.now(timezone.utc).isoformat(),
        "classification": classification,
        "root_cause": root_cause,
        "engine": "deterministic-classifier",
        "broken_selector": None,
        "suggested_selector": None,
        "confidence": None,
        "recommended_action": "",
        "patch_file": None,
        "unified_diff": None,
    }

    if classification == "Backend/Chaos Fault":
        result["recommended_action"] = (
            "Verify backend health/schema contracts and ensure ChaosPulse fault rules are reset "
            "or retries/circuit-breakers handle transient 503/429 responses."
        )
        return result

    broken_selector = (
        _extract_broken_selector(traceback_text, str(meta.get("exception_message") or "")) or ""
    )
    result["broken_selector"] = broken_selector

    suggested_selector: Optional[str] = None
    confidence = 0.0
    engine = "deterministic-dom-matcher"
    llm_reason = ""

    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    openai_key = os.getenv("OPENAI_API_KEY", "").strip()

    if gemini_key and dom_html and broken_selector:
        try:
            llm_out = _query_gemini_rest(gemini_key, traceback_text, broken_selector, dom_html)
            if llm_out:
                suggested_selector = str(llm_out["suggested_selector"])
                confidence = float(llm_out.get("confidence", 0.9))
                llm_reason = str(llm_out.get("root_cause", ""))
                engine = "gemini-rest"
        except Exception:
            suggested_selector = None

    if suggested_selector is None and openai_key and dom_html and broken_selector:
        try:
            llm_out = _query_openai_rest(openai_key, traceback_text, broken_selector, dom_html)
            if llm_out:
                suggested_selector = str(llm_out["suggested_selector"])
                confidence = float(llm_out.get("confidence", 0.9))
                llm_reason = str(llm_out.get("root_cause", ""))
                engine = "openai-rest"
        except Exception:
            suggested_selector = None

    if suggested_selector is None and dom_html and broken_selector:
        suggested_selector, confidence, llm_reason = deterministic_dom_match(
            dom_html, broken_selector, test_name
        )
        engine = "deterministic-dom-matcher"

    result["engine"] = engine
    result["suggested_selector"] = suggested_selector
    result["confidence"] = confidence
    if llm_reason:
        result["root_cause"] = f"{root_cause} {llm_reason}"

    test_file: Optional[Path] = None
    if meta.get("test_file"):
        candidate = Path(meta["test_file"])
        if not candidate.is_absolute():
            candidate = REPO_ROOT / candidate
        if candidate.exists():
            test_file = candidate
    if test_file is None:
        test_file = _extract_test_file_from_traceback(traceback_text)

    if test_file and broken_selector and suggested_selector:
        diff_text = generate_unified_diff(test_file, broken_selector, suggested_selector)
        if diff_text:
            patches_dir.mkdir(parents=True, exist_ok=True)
            patch_path = patches_dir / f"{failure_dir.name}.diff"
            patch_path.write_text(diff_text, encoding="utf-8")
            (failure_dir / "healer_patch.diff").write_text(diff_text, encoding="utf-8")
            try:
                rel_patch = patch_path.resolve().relative_to(REPO_ROOT.resolve()).as_posix()
            except ValueError:
                rel_patch = str(patch_path)
            result["patch_file"] = rel_patch
            result["unified_diff"] = diff_text
            result["recommended_action"] = (
                f"Apply patch {rel_patch} to update locator '{broken_selector}' -> '{suggested_selector}'."
            )
            return result

    result["recommended_action"] = (
        f"Update locator '{broken_selector}' to '{suggested_selector or 'stable data-testid'}'."
    )
    return result


def analyze_all_failures(
    failures_dir: Path = DEFAULT_FAILURES_DIR,
    patches_dir: Path = DEFAULT_PATCHES_DIR,
    report_path: Path = DEFAULT_REPORT_PATH,
) -> dict[str, Any]:
    """Analyze all failure directories and persist healer_report.json."""
    analyses: list[dict[str, Any]] = []
    if failures_dir.exists():
        subdirs = sorted(
            [p for p in failures_dir.iterdir() if p.is_dir()],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for subdir in subdirs:
            analyses.append(analyze_failure_dir(subdir, patches_dir=patches_dir))

    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "total_failures_analyzed": len(analyses),
        "analyses": analyses,
    }
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="ChaosPulse AI Root-Cause & Self-Healing Agent")
    parser.add_argument("--failures-dir", type=Path, default=DEFAULT_FAILURES_DIR)
    parser.add_argument("--patches-dir", type=Path, default=DEFAULT_PATCHES_DIR)
    parser.add_argument("--report-path", type=Path, default=DEFAULT_REPORT_PATH)
    args = parser.parse_args()

    report = analyze_all_failures(
        failures_dir=args.failures_dir,
        patches_dir=args.patches_dir,
        report_path=args.report_path,
    )
    print(f"[ChaosPulse Healer] Analyzed {report['total_failures_analyzed']} failure(s).")
    for item in report["analyses"]:
        print(
            f" - {item['failure_id']}: {item['classification']} | "
            f"engine={item['engine']} | patch={item.get('patch_file') or 'none'}"
        )
        if item.get("unified_diff"):
            print(item["unified_diff"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
