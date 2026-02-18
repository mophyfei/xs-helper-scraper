# xs-helper-scraper

Automated scraper for [xs-helper](https://github.com/mophyfei/xs-helper) training data.

## How it works

1. Every Monday at 9:00 AM (UTC+8), GitHub Actions runs the scraper
2. The scraper checks [XS Help](https://xshelp.xq.com.tw/XSHelp/) for new/updated documentation
3. New pages are downloaded, converted to clean Markdown, and pushed to the [xs-helper](https://github.com/mophyfei/xs-helper) repo

## Manual trigger

Go to **Actions** tab → **Weekly XS Helper Scraper** → **Run workflow**

- `full_refresh: false` (default) — only downloads new pages
- `full_refresh: true` — re-downloads all ~1400 pages

## Setup

### 1. Create a Personal Access Token (PAT)

1. Go to GitHub → Settings → Developer settings → Fine-grained tokens
2. Create a new token with:
   - Repository access: Only `mophyfei/xs-helper`
   - Permissions: Contents → Read and write
3. Copy the token

### 2. Add the secret

1. Go to this repo → Settings → Secrets and variables → Actions
2. New repository secret:
   - Name: `XS_HELPER_PAT`
   - Value: paste the token from step 1

### 3. Done

The workflow will run automatically every Monday, or you can trigger it manually.

## Local usage

```bash
pip install -r requirements.txt

# Incremental update (skip existing files)
python xs_scraper.py --no-git

# Full refresh (re-download everything)
python xs_scraper.py --full --no-git
```
