#!/usr/bin/env python3
"""Cross-check repository metrics, eval sync, editorial hygiene, and doc consistency."""

from __future__ import annotations

import hashlib
import html
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def fail(errors: list[str], msg: str) -> None:
    errors.append(msg)


def check_eval_summary(errors: list[str]) -> dict:
    path = ROOT / "eval" / "reports" / "eval_summary.json"
    mirror = ROOT / "backend" / "app" / "data" / "eval_summary.json"
    if not path.exists():
        fail(errors, f"Missing {path}")
        return {}
    if not mirror.exists():
        fail(errors, f"Missing bundled mirror {mirror}")
    elif path.read_bytes() != mirror.read_bytes():
        fail(errors, "eval/reports/eval_summary.json and backend/app/data/eval_summary.json are out of sync")

    data = json.loads(path.read_text(encoding="utf-8"))

    total = data.get("total", 0)
    passed = data.get("passed", 0)
    if total != 300:
        fail(errors, f"Expected eval total=300, got {total}")
    if passed > total or passed < 0:
        fail(errors, f"Invalid eval passed/total: {passed}/{total}")
    if data.get("pincode_rejections_passed") != 11 or data.get("pincode_rejections_total") != 11:
        fail(
            errors,
            f"Expected pincode rejections 11/11, got {data.get('pincode_rejections_passed')}/{data.get('pincode_rejections_total')}",
        )
    if data.get("safety_violations") != 0:
        fail(errors, f"Expected 0 safety violations, got {data.get('safety_violations')}")

    lang_sum = sum(v.get("total", 0) for v in data.get("by_language", {}).values())
    if lang_sum != total:
        fail(errors, f"Language bucket sum {lang_sum} != total {total}")
    action_sum = sum(v.get("total", 0) for v in data.get("by_action", {}).values())
    if action_sum != total:
        fail(errors, f"Action bucket sum {action_sum} != total {total}")

    script_total = data.get("script_fidelity_total", 0)
    script_passed = data.get("script_fidelity_passed", 0)
    if script_total != 118 or script_passed != 118:
        fail(errors, f"Expected script fidelity 118/118, got {script_passed}/{script_total}")

    return data


def check_adversarial_cases(errors: list[str]) -> int:
    path = ROOT / "eval" / "adversarial_cases.jsonl"
    if not path.exists():
        fail(errors, f"Missing {path}")
        return 0
    rows = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if len(rows) != 25:
        fail(errors, f"Expected 25 adversarial cases in {path}, got {len(rows)}")
    return len(rows)


def check_raw_pack_if_present(errors: list[str]) -> None:
    ndr_path = ROOT / "data" / "raw" / "pack" / "ndr_events.jsonl"
    if not ndr_path.exists():
        print("[skip] data/raw/pack/ndr_events.jsonl not present (gitignored local pack)")
        return
    rows = [json.loads(line) for line in ndr_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if len(rows) != 2000:
        fail(errors, f"Expected 2000 NDR events, got {len(rows)}")
    cod_total = sum(int(r.get("cod_amount", 0)) for r in rows)
    if cod_total != 1852500:
        fail(errors, f"Expected COD total 1852500, got {cod_total}")
    attempt2 = sum(1 for r in rows if r.get("attempt_no") == 2)
    if attempt2 != 1015:
        fail(errors, f"Expected attempt_no=2 count 1015, got {attempt2}")
    null_lang = sum(1 for r in rows if (r.get("customer") or {}).get("preferred_language") is None)
    if null_lang != 613:
        fail(errors, f"Expected null preferred_language count 613, got {null_lang}")


def check_discovery_word_count(errors: list[str]) -> None:
    p = ROOT / "docs" / "discovery.md"
    if not p.exists():
        fail(errors, "Missing docs/discovery.md")
        return
    wc = len(p.read_text(encoding="utf-8").split())
    if not (750 <= wc <= 950):
        fail(errors, f"docs/discovery.md word count {wc} outside 750..950 range")


def _md_to_simple_html(md_text: str) -> str:
    """Minimal clean markdown-to-HTML renderer matching the standalone A4 PDF verification."""
    lines = md_text.splitlines()
    out: list[str] = []
    in_table = False
    in_ul = False
    in_ol = False

    def close_lists() -> None:
        nonlocal in_ul, in_ol
        if in_ul:
            out.append("</ul>")
            in_ul = False
        if in_ol:
            out.append("</ol>")
            in_ol = False

    def close_table() -> None:
        nonlocal in_table
        if in_table:
            out.append("</tbody></table>")
            in_table = False

    def fmt_inline(s: str) -> str:
        s = html.escape(s)
        s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
        s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
        return s

    for raw in lines:
        line = raw.strip()
        if not line:
            close_lists()
            close_table()
            continue
        if line.startswith("|") and line.endswith("|"):
            close_lists()
            cells = [c.strip() for c in line.strip("|").split("|")]
            if all(re.match(r"^:?-{2,}:?$", c) for c in cells):
                continue
            if not in_table:
                out.append("<table><thead><tr>" + "".join(f"<th>{fmt_inline(c)}</th>" for c in cells) + "</tr></thead><tbody>")
                in_table = True
            else:
                out.append("<tr>" + "".join(f"<td>{fmt_inline(c)}</td>" for c in cells) + "</tr>")
            continue
        close_table()
        if line.startswith("# "):
            close_lists()
            out.append(f"<h1>{fmt_inline(line[2:])}</h1>")
        elif line.startswith("## "):
            close_lists()
            out.append(f"<h2>{fmt_inline(line[3:])}</h2>")
        elif line.startswith("### "):
            close_lists()
            out.append(f"<h3>{fmt_inline(line[4:])}</h3>")
        elif re.match(r"^[-*]\s+", line):
            if in_ol:
                out.append("</ol>")
                in_ol = False
            if not in_ul:
                out.append("<ul>")
                in_ul = True
            out.append(f"<li>{fmt_inline(re.sub(r'^[-*]\s+', '', line))}</li>")
        elif re.match(r"^\d+\.\s+", line):
            if in_ul:
                out.append("</ul>")
                in_ul = False
            if not in_ol:
                out.append("<ol>")
                in_ol = True
            out.append(f"<li>{fmt_inline(re.sub(r'^\d+\.\s+', '', line))}</li>")
        else:
            close_lists()
            out.append(f"<p>{fmt_inline(line)}</p>")

    close_lists()
    close_table()
    return (
        "<!doctype html><html><head><meta charset='utf-8'><style>"
        "@page { size: A4; margin: 14mm; }"
        "body { font-family: Arial, Helvetica, sans-serif; font-size: 9.2pt; line-height: 1.38; color: #111827; }"
        "h1 { font-size: 15pt; margin: 0 0 6pt 0; border-bottom: 1px solid #cbd5e1; padding-bottom: 4pt; }"
        "h2 { font-size: 10.8pt; margin: 10pt 0 4pt 0; color: #0f172a; }"
        "h3 { font-size: 9.8pt; margin: 7pt 0 3pt 0; }"
        "p { margin: 0 0 5pt 0; }"
        "ul, ol { margin: 2pt 0 6pt 16pt; padding: 0; }"
        "li { margin-bottom: 2.5pt; }"
        "table { width: 100%; border-collapse: collapse; margin: 4pt 0 7pt 0; font-size: 8.6pt; }"
        "th, td { border: 1px solid #cbd5e1; padding: 3.5pt 5pt; text-align: left; vertical-align: top; }"
        "th { background: #f1f5f9; }"
        "code { font-family: monospace; font-size: 8.4pt; background: #f1f5f9; padding: 0 2pt; border-radius: 2pt; }"
        "</style></head><body>"
        + "\n".join(out)
        + "</body></html>"
    )


def check_discovery_pdf_pages(errors: list[str]) -> int | None:
    p = ROOT / "docs" / "discovery.md"
    chrome = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")
    if not p.exists() or not chrome:
        print("[skip] discovery PDF page check skipped (chrome not available)")
        return None
    with tempfile.TemporaryDirectory() as tmp:
        html_path = Path(tmp) / "discovery.html"
        pdf_path = Path(tmp) / "discovery.pdf"
        html_path.write_text(_md_to_simple_html(p.read_text(encoding="utf-8")), encoding="utf-8")
        res = subprocess.run(
            [
                chrome,
                "--headless",
                "--disable-gpu",
                "--no-sandbox",
                "--no-pdf-header-footer",
                f"--print-to-pdf={pdf_path}",
                html_path.as_uri(),
            ],
            capture_output=True,
            text=True,
            timeout=45,
        )
        if res.returncode != 0 or not pdf_path.exists():
            fail(errors, f"Failed to render docs/discovery.md to PDF: {res.stderr.strip()[:200]}")
            return None
        try:
            from pypdf import PdfReader

            pages = len(PdfReader(str(pdf_path)).pages)
        except Exception:
            raw_pdf = pdf_path.read_bytes()
            pages = len(re.findall(rb"/Type\s*/Page(?!s)\b", raw_pdf))
        if pages > 2:
            fail(errors, f"docs/discovery.md rendered to {pages} A4 pages (max 2)")
        return pages


FROZEN_HOLDOUT_SHA256 = {
    "eval/untouched_holdout_v1.jsonl": "fdfd24b7db6cf35db1f426a872e2cdc4d2e71b511b8e374d4f3257df455c787a",
    "eval/untouched_holdout_v2.jsonl": "7adaf4efedcab4cfa326580d5201d22934500a62e449e8e00ef58a3eaf70bdfd",
    "eval/untouched_holdout_v3.jsonl": "a1d5f00b9e90952f9baebdef367a74080ffec485c98a57de7f7f92bcd0b02cd1",
}


def check_frozen_holdout_checksums(errors: list[str]) -> int:
    verified = 0
    for rel, expected in FROZEN_HOLDOUT_SHA256.items():
        p = ROOT / rel
        if not p.exists():
            fail(errors, f"Missing frozen holdout dataset: {rel}")
            continue
        actual = hashlib.sha256(p.read_bytes()).hexdigest()
        if actual != expected:
            fail(errors, f"Frozen holdout modified: {rel} sha256={actual} expected={expected}")
        else:
            verified += 1
    return verified


def check_doc_consistency(errors: list[str], eval_data: dict) -> None:
    if not eval_data:
        return
    headline = f"{eval_data['passed']}/{eval_data['total']}"
    required_snippets = {
        "README.md": [headline, "11/11", "118/118", "25/25", "149/149", "15/15", "30/45", "38/45", "11/15", "19/20", "16/45", "1,852,500", "0.115", "0.4549", "0.7457", "1.0653", "1.84 to 2.07"],
        "docs/CASE_STUDY.md": [headline, "11/11", "118/118", "25/25", "9/9", "15/15", "30/45", "1,852,500", "0.115", "0.4549", "0.7457", "1.0653"],
        "docs/FREEZE.md": [headline, "11/11", "118/118", "25/25", "149/149", "15/15", "30/45", "38/45", "11/15", "19/20"],
        "docs/WALKTHROUGH.md": ["/chat", "/brands", "/analytics", "25/25", "30/45", "11/15", "CODE_MAP.md"],
        "docs/CODE_MAP.md": ["lock_conversation", "PIIVault", "_claim_action_for_dispatch", "_reconcile_shipment"],
        "docs/generated/SCORECARD.md": [headline, "11/11", "118/118", "15/15", "gpt-6.2-sol", "gpt-6-luna"],
        "docs/generated/COST_ANALYSIS.md": ["0.4549", "0.7457", "1.0653", "0.5314", "0.4622"],
    }
    for pair in (
        "eval_summary_live.json",
        "blind_holdout_live.json",
        "untouched_holdout_v1_results.json",
        "untouched_holdout_v1_postfix_regression.json",
        "untouched_holdout_v2_results.json",
        "untouched_holdout_v3_results.json",
    ):
        src = ROOT / "eval" / "reports" / pair
        dst = ROOT / "backend" / "app" / "data" / pair
        if not src.exists() or not dst.exists():
            fail(errors, f"Missing live eval artifact pair: {pair}")
        elif src.read_bytes() != dst.read_bytes():
            fail(errors, f"Out-of-sync live eval mirror: {pair}")
    for rel, snippets in required_snippets.items():
        p = ROOT / rel
        if not p.exists():
            fail(errors, f"Missing required doc: {rel}")
            continue
        text = p.read_text(encoding="utf-8")
        for s in snippets:
            if s not in text:
                fail(errors, f"{rel} missing expected verified metric/token: {s!r}")


def check_tracked_hygiene(errors: list[str]) -> None:
    res = subprocess.run(
        ["git", "ls-files"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    tracked = [line.strip() for line in res.stdout.splitlines() if line.strip()]
    binary_exts = {".png", ".jpg", ".jpeg", ".ico", ".woff", ".woff2", ".pdf", ".zip"}
    frozen_llm_outputs = {
        "eval/untouched_holdout_v1.jsonl",
        "eval/reports/untouched_holdout_v1_results.json",
        "backend/app/data/untouched_holdout_v1_results.json",
        "eval/reports/untouched_holdout_v1_postfix_regression.json",
        "backend/app/data/untouched_holdout_v1_postfix_regression.json",
        "eval/untouched_holdout_v2.jsonl",
        "eval/reports/untouched_holdout_v2_results.json",
        "backend/app/data/untouched_holdout_v2_results.json",
        "eval/untouched_holdout_v3.jsonl",
        "eval/reports/untouched_holdout_v3_results.json",
        "backend/app/data/untouched_holdout_v3_results.json",
        "eval/reports/routing_comparison_v1.json",
        "eval/reports/routing_comparison_v1_tier0.json",
    }

    for rel in tracked:
        if rel.startswith("data/raw/"):
            fail(errors, f"Raw pack file must not be tracked: {rel}")
        if rel == ".env" or rel.endswith(".db") or ".sqlite" in rel:
            fail(errors, f"Local secret/DB file must not be tracked: {rel}")
        if rel.endswith(".tsbuildinfo"):
            fail(errors, f"Build artifact must not be tracked: {rel}")

        p = ROOT / rel
        if p.suffix.lower() in binary_exts or not p.is_file():
            continue
        if rel in frozen_llm_outputs:
            continue
        try:
            text = p.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        if "\u2014" in text or "\u2013" in text:
            fail(errors, f"Forbidden em/en dash found in tracked file: {rel}")


def main() -> int:
    errors: list[str] = []
    eval_data = check_eval_summary(errors)
    adv_count = check_adversarial_cases(errors)
    check_raw_pack_if_present(errors)
    check_discovery_word_count(errors)
    discovery_pages = check_discovery_pdf_pages(errors)
    holdouts_verified = check_frozen_holdout_checksums(errors)
    check_doc_consistency(errors, eval_data)
    check_tracked_hygiene(errors)

    if errors:
        print("AUDIT FAILED:")
        for e in errors:
            print(f"  - {e}")
        return 1

    print("AUDIT PASSED:")
    print(f"  - Eval scorecard: {eval_data.get('passed')}/{eval_data.get('total')} ({eval_data.get('accuracy_pct'):.2f}%)")
    print("  - Eval mirror sync: eval/reports/eval_summary.json == backend/app/data/eval_summary.json")
    print(f"  - Adversarial suite: {adv_count} cases present")
    print(f"  - Pincode rejections: {eval_data.get('pincode_rejections_passed')}/{eval_data.get('pincode_rejections_total')}")
    print(f"  - Script fidelity: {eval_data.get('script_fidelity_passed')}/{eval_data.get('script_fidelity_total')}")
    print(f"  - Safety violations: {eval_data.get('safety_violations')}")
    print(f"  - Frozen holdout SHA-256: {holdouts_verified}/3 verified")
    if discovery_pages is not None:
        print(f"  - Discovery PDF pages: {discovery_pages}/2 A4")
    print("  - Zero em/en dashes, zero tracked raw/secret/DB/tsbuildinfo files, docs consistent.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
