"""
gmail-auto-labeler — rule-based Gmail inbox labeler / declutterer.

Reads rules from a YAML config (label NAMES + Gmail search queries), then for
each rule labels matching inbox mail and (optionally) archives it. Conservative:
never deletes, skips starred threads by default, leaves anything that matches no
rule untouched. Dry-run unless --live (or ETL_MODE=live).

Credentials: set the GMAIL_TOKEN_JSON env var (contents of token.json) for CI, or
keep a local token.json (run get_token.py once to mint it). No secrets live in
this file or the config.
"""
import os
import sys
import json
import argparse

import yaml
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

SCOPES = ["https://www.googleapis.com/auth/gmail.modify"]


def load_creds(token_path):
    raw = os.environ.get("GMAIL_TOKEN_JSON")
    if raw:
        creds = Credentials.from_authorized_user_info(json.loads(raw), SCOPES)
    elif os.path.exists(token_path):
        creds = Credentials.from_authorized_user_file(token_path, SCOPES)
    else:
        sys.exit("No credentials. Set GMAIL_TOKEN_JSON env var, or run get_token.py "
                 "to create token.json, or pass --token <path>.")
    if not creds.valid:
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
            if not raw and token_path:
                with open(token_path, "w") as f:
                    f.write(creds.to_json())
        else:
            sys.exit("Credentials invalid/expired and not refreshable. Re-run get_token.py. "
                     "(If using CI, ensure your OAuth app is 'In production' so refresh "
                     "tokens don't expire weekly.)")
    return creds


def resolve_labels(svc, rules, create_missing):
    """Map each rule's label NAME to its Gmail label id (create if requested)."""
    existing = {l["name"]: l["id"] for l in svc.users().labels().list(userId="me").execute()["labels"]}
    name_to_id = {}
    for r in rules:
        name = r["label"]
        if name in existing:
            name_to_id[name] = existing[name]
        elif create_missing:
            created = svc.users().labels().create(userId="me", body={
                "name": name, "labelListVisibility": "labelShow",
                "messageListVisibility": "show"}).execute()
            existing[name] = created["id"]
            name_to_id[name] = created["id"]
            print(f"Created label: {name}")
        else:
            print(f"WARNING: label '{name}' not found — skipping its rule. "
                  f"Create it in Gmail, or run with --create-labels.")
    return name_to_id


def search_ids(svc, q):
    ids, tok = [], None
    while True:
        r = svc.users().messages().list(userId="me", q=q, maxResults=100, pageToken=tok).execute()
        ids += [m["id"] for m in r.get("messages", [])]
        tok = r.get("nextPageToken")
        if not tok:
            break
    return ids


def main():
    ap = argparse.ArgumentParser(description="Rule-based Gmail inbox labeler/declutterer")
    ap.add_argument("--config", default="config.yaml", help="path to rules YAML")
    ap.add_argument("--token", default="token.json", help="path to token.json (ignored if GMAIL_TOKEN_JSON set)")
    ap.add_argument("--live", action="store_true", help="actually apply changes (default: dry-run)")
    ap.add_argument("--create-labels", action="store_true", help="create configured labels that don't exist yet")
    args = ap.parse_args()

    live = args.live or os.environ.get("ETL_MODE", "").lower() == "live"

    with open(args.config, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    s = cfg.get("settings", {})
    archive = s.get("archive", True)
    skip_starred = s.get("skip_starred", True)
    inbox_only = s.get("inbox_only", True)
    rules = cfg.get("rules", [])
    llm_cfg = s.get("llm", {}) or {}

    svc = build("gmail", "v1", credentials=load_creds(args.token))
    name_to_id = resolve_labels(svc, rules, args.create_labels)

    parts = []
    if inbox_only:
        parts.append("in:inbox")
    if skip_starred:
        parts.append("-is:starred")
    prefix = " ".join(parts)

    print(f"=== gmail-auto-labeler  mode={'LIVE' if live else 'DRY-RUN'} ===")
    assigned, summary = set(), {}
    for r in rules:
        name = r["label"]
        if name not in name_to_id:
            continue
        lid = name_to_id[name]
        ids = set()
        for q in r.get("queries", []):
            ids.update(search_ids(svc, f"{prefix} {q}".strip()))
        ids = list(ids - assigned)
        assigned.update(ids)
        summary[name] = len(ids)
        if not ids:
            continue
        print(f"\n[{name}] {len(ids)} message(s)")
        for mid in ids[:25]:
            try:
                m = svc.users().messages().get(userId="me", id=mid, format="metadata",
                        metadataHeaders=["Subject", "From"]).execute()
                h = {x["name"].lower(): x["value"] for x in m.get("payload", {}).get("headers", [])}
                print(f"    - {h.get('from','')[:40]} | {h.get('subject','')[:60]}")
            except HttpError:
                pass
        if live:
            body = {"ids": ids, "addLabelIds": [lid]}
            if archive:
                body["removeLabelIds"] = ["INBOX"]
            svc.users().messages().batchModify(userId="me", body=body).execute()
            print(f"    APPLIED to {len(ids)}" + (" (archived)" if archive else ""))
        else:
            print("    (dry-run)")

    # ── Optional LLM fallback: classify inbox mail no rule matched ────────────
    if llm_cfg.get("enabled"):
        from llm_classifier import LLMClassifier, OTHER
        rank = {"low": 0, "medium": 1, "high": 2}
        min_conf = rank.get(str(llm_cfg.get("min_confidence", "medium")).lower(), 1)
        taxonomy = [{"label": r["label"], "description": r.get("description", "")} for r in rules]
        clf = LLMClassifier(taxonomy, model=llm_cfg.get("model", "claude-haiku-4-5"))
        candidates = [m for m in search_ids(svc, prefix) if m not in assigned]
        emails = []
        for mid in candidates:
            try:
                m = svc.users().messages().get(userId="me", id=mid, format="metadata",
                        metadataHeaders=["Subject", "From"]).execute()
                h = {x["name"].lower(): x["value"] for x in m.get("payload", {}).get("headers", [])}
                emails.append({"id": mid, "from": h.get("from", ""),
                               "subject": h.get("subject", ""), "snippet": m.get("snippet", "")})
            except HttpError:
                pass
        print(f"\n[LLM fallback] classifying {len(emails)} unmatched email(s) with {clf.model}")
        if emails:
            results = (clf.classify_batch(emails) if llm_cfg.get("use_batch")
                       else {e["id"]: clf.classify(e) for e in emails})
            for mid, res in results.items():
                label = res.get("label", OTHER)
                if label == OTHER or label not in name_to_id:
                    continue
                if rank.get(str(res.get("confidence", "low")).lower(), 0) < min_conf:
                    continue
                summary[f"LLM:{label}"] = summary.get(f"LLM:{label}", 0) + 1
                if live:
                    body = {"addLabelIds": [name_to_id[label]]}
                    if archive:
                        body["removeLabelIds"] = ["INBOX"]
                    svc.users().messages().modify(userId="me", id=mid, body=body).execute()
                    print(f"    {mid} -> {label} ({res.get('confidence')}) APPLIED")
                else:
                    print(f"    {mid} -> {label} ({res.get('confidence')}) (dry-run)")

    print("\n=== SUMMARY ===")
    for k, v in summary.items():
        print(f"  {k:30s} {v:>4d}")
    print(f"  {'TOTAL':30s} {sum(summary.values()):>4d}")
    print(f"mode={'LIVE' if live else 'DRY-RUN'}")


if __name__ == "__main__":
    main()
