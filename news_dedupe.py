name: Deduplicate & Summarize News History

on:
  workflow_dispatch:
    inputs:
      max_batches:
        description: "Max Gemini batches (15 items per batch) for this pass"
        required: false
        default: "10"
        type: choice
        options:
          - "0"
          - "3"
          - "5"
          - "10"
          - "15"
          - "20"
      retag_days:
        description: "Re-triage legacy (old-schema) items from the last N days (0 = off)"
        required: false
        default: "0"
        type: choice
        options:
          - "0"
          - "7"
          - "14"
          - "30"
      rebuild_data_json:
        description: "Also rebuild data.json after updating news_history.json"
        required: false
        default: "true"
        type: choice
        options:
          - "true"
          - "false"

permissions:
  contents: write

concurrency:
  group: news-history
  cancel-in-progress: false

jobs:
  dedupe-summarize-news:
    runs-on: ubuntu-latest
    timeout-minutes: 10

    steps:
      - name: Checkout repository
        uses: actions/checkout@v4

      - name: Set up Python
        uses: actions/setup-python@v5
        with:
          python-version: "3.11"

      - name: Install dependencies
        run: pip install requests

      - name: Prune (45 days), deduplicate & triage news_history.json
        env:
          GEMINI_API_KEY: ${{ secrets.GEMINI_API_KEY }}
          MAX_BATCHES: ${{ inputs.max_batches }}
          RETAG_DAYS: ${{ inputs.retag_days }}
          MAINT_BUDGET_SEC: "480"
        run: python dedupe_summarize_news.py

      - name: Rebuild data.json (optional)
        if: ${{ inputs.rebuild_data_json == 'true' }}
        run: python build_data.py

      - name: Commit updated news_history.json and data.json
        run: |
          git config user.name "github-actions[bot]"
          git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
          git add news_history.json
          if [ "${{ inputs.rebuild_data_json }}" = "true" ]; then
            git add data.json
          fi
          if git diff --staged --quiet; then
            echo "No changes to commit"
          else
            git commit -m "chore: dedupe & triage news_history.json [skip ci]"
            git pull --rebase origin main || true
            git push
          fi
