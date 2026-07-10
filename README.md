## Linux Setup

On Debian or Ubuntu:

```bash
sudo apt update
sudo apt install python3 python3-venv
```

Create and activate a virtual environment:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r google_maps_reviews_requirements.txt
python -m playwright install --with-deps chromium
```

Run the exporter:

```bash
python google_maps_reviews.py \
  --query "Business Name City Country" \
  --mode browser \
  --headed
```

## Windows Setup

Install Python from <https://www.python.org/downloads/>. During installation, enable **Add python.exe to PATH**.

Open PowerShell in the project folder and run:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r google_maps_reviews_requirements.txt
python -m playwright install chromium
```

If PowerShell blocks activation scripts, run this once in the same PowerShell window:

```powershell
Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser
```

Then activate again:

```powershell
.\.venv\Scripts\Activate.ps1
```

Run the exporter:

```powershell
python google_maps_reviews.py --query "Business Name City Country" --mode browser --headed
```

## Basic Usage

Every run must identify the business. The simplest option is a business name plus its city or country:

```bash
python google_maps_reviews.py \
  --query "Business Name City Country" \
  --mode browser \
  --headed
```

For more reliable targeting, copy the listing URL from Google Maps:

```bash
python google_maps_reviews.py \
  --mode browser \
  --headed \
  --maps-url "https://www.google.com/maps/place/..." \
  --limit 250 \
  --out-json exports/reviews.json \
  --out-csv exports/reviews.csv
```

There is no built-in business or listing ID. This prevents an omitted argument from accidentally exporting somebody else's reviews.

### Endpoint Mode

The legacy endpoint mode requires a Google Maps data ID in the form `0x...:0x...`:

```bash
python google_maps_reviews.py \
  --mode endpoint \
  --data-id "0x1234:0x5678"
```

In `auto` mode, `--data-id` is tried first when supplied. Add `--query` or `--maps-url` as well to allow browser fallback:

```bash
python google_maps_reviews.py \
  --mode auto \
  --data-id "0x1234:0x5678" \
  --query "Business Name City Country"
```

On Windows PowerShell, use backticks for multi-line commands:

```powershell
python google_maps_reviews.py `
  --mode browser `
  --headed `
  --maps-url "https://www.google.com/maps/place/..." `
  --limit 250 `
  --out-json exports/reviews.json `
  --out-csv exports/reviews.csv
```

## Options

```text
--query TEXT                     Search query to open in Google Maps
--maps-url URL                   Direct Google Maps listing URL
--data-id ID                     Optional 0x...:0x... ID for endpoint mode
--limit NUMBER                   Maximum reviews to capture
--sort newest|relevance|highest|lowest
--mode auto|endpoint|browser     Fetch mode
--headed                         Show the browser window
--user-data-dir PATH             Use a persistent browser profile
--out-json PATH                  JSON output path
--out-csv PATH                   CSV output path
```