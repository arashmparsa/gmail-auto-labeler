# gmail-auto-labeler

A configurable, **hybrid rule + LLM** Gmail auto-labeler and inbox declutterer.
Deterministic rules handle the obvious mail for free and instantly; an optional
Claude classifier labels only what the rules miss. Conservative by design: it
**never deletes**, skips starred threads, and leaves anything it can't confidently
classify in the inbox. Runs locally or on a schedule (e.g. GitHub Actions).

## How it works

```
Inbox mail ─▶ Rules (sender/subject queries, first match wins) ─┬─▶ label (+ archive)
                                                                │
                          unmatched ─▶ Claude classifier ───────┘  (optional)
                          (taxonomy as a JSON-schema enum,
                           prompt-cached, single or Batch API)
```

- **Rules** — fast, deterministic, free. Defined in `config.yaml` as label + Gmail queries.
- **LLM fallback (optional)** — for rule-misses, Claude picks one label from your
  taxonomy. The label set is enforced as a JSON-schema enum, so it can never invent
  a label. The taxonomy is sent as a cached system prompt (reused across emails), and
  large backlogs can run through the Batch API at 50% cost.
- **Label names, not IDs** — rules reference labels by name; the tool resolves (or
  creates) the Gmail label IDs at runtime, so the config is portable.

## Setup

### 1. Install
```bash
pip install -r requirements.txt
```

### 2. Get a Gmail token
1. In [Google Cloud Console](https://console.cloud.google.com/), enable the **Gmail API**.
2. Create an **OAuth client ID → Desktop app**, download it as `credentials.json` here.
3. Run `python get_token.py` → completes a browser flow and writes `token.json`.

### 3. Configure
```bash
cp config.example.yaml config.yaml
# edit config.yaml: your labels, descriptions, and Gmail queries
```

### 4. (Optional) Enable the Claude fallback
Set `settings.llm.enabled: true` in `config.yaml` and export your key:
```bash
export ANTHROPIC_API_KEY=sk-ant-...
```
Default model is `claude-haiku-4-5` (cheapest, ideal for high-volume classification);
set `model: claude-opus-4-8` for maximum accuracy. Set `use_batch: true` to label a
large backlog cheaply via the Batch API.

## Usage

```bash
# Dry run — prints what it WOULD label/archive, changes nothing
python gmail_labeler.py

# Create any labels in your config that don't exist yet
python gmail_labeler.py --create-labels

# Apply for real
python gmail_labeler.py --live
```

Run it on a schedule with cron or GitHub Actions (store `token.json` contents and
`ANTHROPIC_API_KEY` as encrypted Secrets; never commit them).

## Configuration reference

```yaml
settings:
  archive: true          # remove from inbox after labeling
  skip_starred: true     # never touch starred threads
  inbox_only: true       # only process current inbox
  llm:
    enabled: false
    model: claude-haiku-4-5
    min_confidence: medium   # apply LLM label only at >= this confidence
    use_batch: false
rules:
  - label: "Receipts"
    description: "Order confirmations and receipts."   # used by the LLM taxonomy
    queries:
      - 'subject:"order confirmation"'
```

## Security

- `token.json`, `credentials.json`, and your `ANTHROPIC_API_KEY` are **never** in the
  repo (`.gitignore` blocks them). Use environment variables / CI secrets.
- The tool only ever **adds** labels and removes the `INBOX` label. It never deletes mail.
- To revoke access, remove the app at <https://myaccount.google.com/permissions>.

## License

MIT — see [LICENSE](LICENSE).
