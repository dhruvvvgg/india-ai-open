#!/usr/bin/env python3
"""Cross-check repository metrics, editorial hygiene, and doc consistency."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def fail(errors: list[str], msg: str) -> None:
    errors.append(msg)


def check_eval_summary(errors: list[str]) -> dict:
    path = ROOT / "eval" / "reports" / "eval_summary.json"
    if not path.exists():
        fail(errors, f"Missing {path}")
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))

    total = data.get("total", 0)
    passed = data.get("passed", 0)
    if total != 300:
        fail(errors, f"Expected eval total=300, got {total}")
    if passed > total or passed < 0:
        fail(errors, f"Invalid eval passed/total: {passed}/{total}")
    if data.get("pincode_rejections_passed") != 11 or data.get("pincode_rejections_total") != 11:
        fail(errors, f"Expected pincode rejections 11/11, got {data.get('pincode_rejections_passed')}/{data.get('pincode_rejections_total')}")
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


def check_doc_consistency(errors: list[str], eval_data: dict) -> None:
    if not eval_data:
        return
    headline = f"{eval_data['passed']}/{eval_data['total']}"
    required_snippets = {
        "README.md": [headline, "11/11", "118/118", "1,852,500", "0.115"],
        "docs/CASE_STUDY.md": [headline, "11/11", "118/118", "1,852,500", "0.115"],
        "docs/FREEZE.md": [headline, "11/11", "118/118", "50/50"],
        "docs/WALKTHROUGH.md": ["/chat", "/brands", "/analytics"],
        "docs/generated/SCORECARD.md": [headline, "11/11", "118/118"],
    }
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
        try:
            text = p.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        if "\u2014" in text or "\u2013" in text:
            fail(errors, f"Forbidden em/en dash found in tracked file: {rel}")


def main() -> int:
    errors: list[str] = []
    eval_data = check_eval_summary(errors)
    check_raw_pack_if_present(errors)
    check_discovery_word_count(errors)
    check_doc_consistency(errors, eval_data)
    check_tracked_hygiene(errors)

    if errors:
        print("AUDIT FAILED:")
        for e in errors:
            print(f"  - {e}")
        return 1

    print("AUDIT PASSED:")
    print(f"  - Eval scorecard: {eval_data.get('passed')}/{eval_data.get('total')} ({eval_data.get('accuracy_pct'):.2f}%)")
    print(f"  - Pincode rejections: {eval_data.get('pincode_rejections_passed')}/{eval_data.get('pincode_rejections_total')}")
    print(f"  - Script fidelity: {eval_data.get('script_fidelity_passed')}/{eval_data.get('script_fidelity_total')}")
    print(f"  - Safety violations: {eval_data.get('safety_violations')}")
    print("  - Zero em/en dashes, zero tracked raw/secret/DB files, docs consistent.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
