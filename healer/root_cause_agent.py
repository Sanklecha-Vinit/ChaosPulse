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
ALL_HTML_VOID_TAGS = {"input", "br", "hr", "img", "meta", "link"}
STOP_TOKENS = {"old", "new", "broken", "the", "and", "for", "with", "test", "page", "xpath"}

CLASSIFICATION_CONTRACT = "API_CONTRACT_VIOLATION"
CLASSIFICATION_RATE_LIMIT = "RATE_LIMIT_FAULT"
CLASSIFICATION_BACKEND_CHAOS = "BACKEND_CHAOS_FAULT"
CLASSIFICATION_LATENCY_SLA = "LATENCY_SLA_BREACH"
CLASSIFICATION_UI_DRIFT = "UI_SELECTOR_DRIFT"
CLASSIFICATION_UNKNOWN = "UNKNOWN_FAILURE"


class _DOMInteractiveParser(HTMLParser):
    """Extract DOM elements and interactive candidates with attributes and text."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.elements: list[dict[str, Any]] = []
        self.all_elements: list[dict[str, Any]] = []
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
        if tag_lower in ALL_HTML_VOID_TAGS:
            elem = {"tag": tag_lower, "attrs": attr_map, "text": ""}
            self.all_elements.append(elem)
            if is_interactive:
                self.elements.append(elem)
        else:
            self._stack.append(entry)

    def handle_data(self, data: str) -> None:
        if self._stack:
            stripped = data.strip()
            if stripped:
                self._stack[-1]["text_parts"].append(stripped)

    def handle_endtag(self, tag: str) -> None:
        if not self._stack:
            return
        entry = self._stack.pop()
        elem = {
            "tag": entry["tag"],
            "attrs": entry["attrs"],
            "text": " ".join(entry["text_parts"]).strip(),
        }
        self.all_elements.append(elem)
        if entry["is_interactive"]:
            self.elements.append(elem)


def _tokenize(text: str) -> set[str]:
    raw_tokens = re.findall(r"[a-zA-Z0-9]+", text.lower())
    return {tok for tok in raw_tokens if len(tok) > 1 and tok not in STOP_TOKENS}


def _extract_broken_selector(traceback_text: str, exception_message: str = "") -> Optional[str]:
    """Extract the failing Playwright CSS or XPath selector, prioritizing call logs."""
    search_targets = [exception_message, traceback_text] if exception_message else [traceback_text]

    for text in search_targets:
        match = re.search(r'waiting for locator\(\s*["\'](.+?)["\']\s*\)', text)
        if match:
            return match.group(1)

    if exception_message:
        for pattern in (
            r'locator\(\s*["\'](.+?)["\']\s*\)',
            r'querySelector\(\s*["\'](.+?)["\']\s*\)',
        ):
            match = re.search(pattern, exception_message)
            if match:
                return match.group(1)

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


def selector_exists_in_dom(dom_html: str, selector: str) -> bool:
    """Verify whether a suggested CSS/Playwright locator matches at least one DOM element."""
    if not dom_html or not selector:
        return False
    parser = _DOMInteractiveParser()
    parser.feed(dom_html)
    elements = parser.all_elements
    if not elements:
        return False

    sel = selector.strip()
    m_testid = re.fullmatch(r'\[data-testid=["\']([^"\']+)["\']\]', sel)
    if m_testid:
        target = m_testid.group(1)
        return any(el["attrs"].get("data-testid") == target for el in elements)

    if sel.startswith("#"):
        target = sel[1:]
        return any(el["attrs"].get("id") == target for el in elements)

    m_aria = re.fullmatch(r'\[aria-label=["\']([^"\']+)["\']\]', sel)
    if m_aria:
        target = m_aria.group(1)
        return any(el["attrs"].get("aria-label") == target for el in elements)

    m_name = re.fullmatch(r'([a-zA-Z0-9_-]+)\[name=["\']([^"\']+)["\']\]', sel)
    if m_name:
        tag_target, name_target = m_name.group(1).lower(), m_name.group(2)
        return any(
            el["tag"] == tag_target and el["attrs"].get("name") == name_target
            for el in elements
        )

    m_has_text = re.fullmatch(r'([a-zA-Z0-9_-]+):has-text\(["\']([^"\']+)["\']\)', sel)
    if m_has_text:
        tag_target, txt = m_has_text.group(1).lower(), m_has_text.group(2)
        return any(el["tag"] == tag_target and txt in el.get("text", "") for el in elements)

    m_class = re.fullmatch(r'([a-zA-Z0-9_-]+)\.([a-zA-Z0-9_-]+)', sel)
    if m_class:
        tag_target, cls_target = m_class.group(1).lower(), m_class.group(2)
        return any(
            el["tag"] == tag_target and cls_target in el["attrs"].get("class", "").split()
            for el in elements
        )

    return any(el["tag"] == sel.lower() for el in elements)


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
    wants_button = any(
        tok in selector_lower for tok in ("btn", "button", "submit", "filter", "checkout")
    )
    wants_input = any(tok in selector_lower for tok in ("input", "search", "box", "field", "email"))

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

        overlap = query_tokens & candidate_tokens
        score += len(overlap) * 1.6

        parts = [attrs.get("data-testid", ""), attrs.get("id", ""), text, attrs.get("class", "")]
        non_empty_parts = [p for p in parts if p]
        best_seq = (
            max(
                difflib.SequenceMatcher(None, selector_lower, part.lower()).ratio()
                for part in non_empty_parts
            )
            if non_empty_parts
            else 0.0
        )
        score += best_seq * 2.0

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
    """Classify failure into one of the canonical ChaosPulse root-cause categories."""
    tb_lower = traceback_text.lower()
    exc_msg = str(meta.get("exception_message") or "")
    combined_lower = f"{tb_lower}\n{exc_msg.lower()}"
    responses = meta.get("browser_responses") or []
    chaos_cfg = meta.get("chaos_config") or {}

    if not traceback_text.strip() and not exc_msg.strip() and not dom_html.strip():
        return (
            CLASSIFICATION_UNKNOWN,
            "Failure artifact directory contains empty or unreadable diagnostic files.",
        )

    # 1. API Contract Violation
    if (
        "validationerror" in combined_lower
        or "jsonschema" in combined_lower
        or "contract schema mismatch" in combined_lower
        or bool(chaos_cfg.get("corrupt_schema"))
    ):
        return (
            CLASSIFICATION_CONTRACT,
            "API contract validation failed because the backend or proxy returned a schema violation.",
        )

    # 2. Rate Limit Fault (HTTP 429)
    rate_limited = any(
        isinstance(resp, dict) and int(resp.get("status", 200)) == 429
        for resp in responses
    )
    if rate_limited or any(
        tok in combined_lower for tok in ("http_429", "http 429", " 429 ", "429 ==", "too many requests")
    ):
        return (
            CLASSIFICATION_RATE_LIMIT,
            "Upstream or proxy rejected requests with HTTP 429 Too Many Requests.",
        )

    # 3. Backend / Chaos Fault (HTTP 500/502/503/504 or connection failure)
    upstream_5xx = any(
        isinstance(resp, dict) and int(resp.get("status", 200)) >= 500
        for resp in responses
    )
    backend_5xx_tokens = (
        "chaospulse injected fault",
        "http_503",
        "http_502",
        "http_500",
        "http 503",
        "http 502",
        "http 500",
        " 503 ",
        " 502 ",
        " 500 ",
        "503 ==",
        "502 ==",
        "500 ==",
        "503 service unavailable",
        "502 bad gateway",
        "httperror",
        "connectionerror",
        "upstream_unreachable",
    )
    if upstream_5xx or any(tok in combined_lower for tok in backend_5xx_tokens):
        return (
            CLASSIFICATION_BACKEND_CHAOS,
            "Upstream or proxy returned HTTP 5xx fault or connection failure under chaos conditions.",
        )

    # 4. Latency SLA Breach
    injected_latency = int(chaos_cfg.get("latency_ms", 0) or 0)
    if any(
        tok in combined_lower
        for tok in ("readtimeout", "connecttimeout", "requests.exceptions.timeout", "sla breach")
    ) or ("timeout" in combined_lower and injected_latency >= 500):
        return (
            CLASSIFICATION_LATENCY_SLA,
            f"Request exceeded latency SLA / timeout threshold (injected latency_ms={injected_latency}).",
        )

    # 5. UI Selector Drift
    broken_selector = _extract_broken_selector(traceback_text, exc_msg)
    if broken_selector and dom_html:
        return (
            CLASSIFICATION_UI_DRIFT,
            f"Playwright timed out waiting for selector '{broken_selector}', while the backend responded normally.",
        )

    if "timeout" in combined_lower and dom_html:
        return (
            CLASSIFICATION_UI_DRIFT,
            "Playwright UI interaction timed out without upstream HTTP errors or latency spike.",
        )

    return (
        CLASSIFICATION_BACKEND_CHAOS,
        "Failure traceback indicates a non-selector backend or assertion error.",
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

    traceback_text = (
        traceback_path.read_text(encoding="utf-8", errors="replace")
        if traceback_path.exists()
        else ""
    )
    meta: dict[str, Any] = {}
    if meta_path.exists():
        try:
            loaded = json.loads(meta_path.read_text(encoding="utf-8", errors="replace"))
            if isinstance(loaded, dict):
                meta = loaded
        except Exception:
            meta = {}
    dom_html = (
        dom_path.read_text(encoding="utf-8", errors="replace") if dom_path.exists() else ""
    )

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

    if classification != CLASSIFICATION_UI_DRIFT:
        if classification == CLASSIFICATION_CONTRACT:
            result["recommended_action"] = (
                "Inspect API response serializer and JSON schema contract; do NOT alter UI selectors."
            )
        elif classification == CLASSIFICATION_RATE_LIMIT:
            result["recommended_action"] = (
                "Implement exponential backoff / retry-after handling for HTTP 429 responses."
            )
        elif classification == CLASSIFICATION_LATENCY_SLA:
            result["recommended_action"] = (
                "Investigate upstream latency regressions or increase client timeout / circuit-breaker budgets."
            )
        elif classification == CLASSIFICATION_UNKNOWN:
            result["recommended_action"] = (
                "Re-run failing test with full diagnostic artifact capture enabled."
            )
        else:
            result["recommended_action"] = (
                "Verify backend health and reset ChaosPulse fault rules; do NOT modify UI selectors."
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
            if llm_out and selector_exists_in_dom(dom_html, str(llm_out["suggested_selector"])):
                suggested_selector = str(llm_out["suggested_selector"])
                confidence = float(llm_out.get("confidence", 0.9))
                llm_reason = str(llm_out.get("root_cause", ""))
                engine = "gemini-rest"
        except Exception:
            suggested_selector = None

    if suggested_selector is None and openai_key and dom_html and broken_selector:
        try:
            llm_out = _query_openai_rest(openai_key, traceback_text, broken_selector, dom_html)
            if llm_out and selector_exists_in_dom(dom_html, str(llm_out["suggested_selector"])):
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

    if suggested_selector and dom_html and not selector_exists_in_dom(dom_html, suggested_selector):
        suggested_selector = None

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
