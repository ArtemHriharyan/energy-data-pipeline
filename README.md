# Energy Data Pipeline

A utility-scale data pipeline built to automate the collection and maintenance of electricity market data from ENTSO-E.

The project was originally developed in response to a request from an energy company that needed a reliable way to maintain historical datasets for economic modelling, forecasting, and market analysis.

The challenge was straightforward:

* Keep several years of electricity market data up to date.
* Avoid manual exports from ENTSO-E.
* Store raw historical data safely.
* Publish only the datasets currently needed by analysts.
* Run everything automatically with minimal maintenance.

This pipeline solves that problem.

## What the pipeline does

The system automatically collects:

* Day-ahead electricity prices
* Electricity consumption (load)
* Generation by technology
* Wind generation
* Solar generation

Source:

ENTSO-E Transparency Platform API

Storage:

Google Drive (Parquet)

Output:

Google Sheets

Automation:

GitHub Actions

## Typical use case

An analyst is building an electricity market model.

They need historical prices, load, wind, and solar production data for multiple countries.

Instead of downloading files manually every month, the pipeline automatically:

1. Checks ENTSO-E for new data.
2. Updates the historical archive.
3. Stores the updated datasets on Google Drive.
4. Rebuilds analytical tables.
5. Publishes selected countries to Google Sheets.

The analyst works with the spreadsheet while the raw history remains safely stored in Google Drive.

## Why Google Drive and not Google Sheets

Google Sheets is excellent for analysis and collaboration.

It is not a good long-term storage system.

As more countries and years are added, spreadsheet limits become a problem.

This project separates storage from reporting:

```text
ENTSO-E API
    ↓
Google Drive (full historical archive)
    ↓
Google Sheets (selected countries only)
```

All historical data is preserved.

Only the countries currently needed by the business are published.

## How country management works

Each country has two independent flags:

```yaml
Lithuania:
  enabled: true
  export: true

Latvia:
  enabled: true
  export: false
```

`enabled` controls data collection.

If enabled is true, the country is downloaded from ENTSO-E and stored on Google Drive.

`export` controls visibility in Google Sheets.

If export is true, the country appears in Google Sheets.

If export is false, the country remains stored on Google Drive but is hidden from the spreadsheet.

This approach allows the project to maintain a large historical archive without hitting Google Sheets limits.

## Architecture

```text
ENTSO-E API
    ↓
update_missing.py
    ↓
Google Drive / Parquet
    ↓
dataset_builder.py
    ↓
upload_to_google_sheets.py
    ↓
Google Sheets
```

## Main features

* Incremental updates
* Automatic retry handling
* Google Drive raw storage
* Google Sheets publishing
* Historical backfill support
* Multi-country support
* Monthly GitHub Actions automation
* Local timezone support
* Automatic leap-day removal

## Quick start

1. Clone the repository.
2. Create a Python virtual environment.
3. Install dependencies.
4. Configure ENTSO-E API access.
5. Configure Google Drive OAuth.
6. Configure Google Sheets service account.
7. Update `countries.yaml`.
8. Run:

```bash
python src/update_missing.py
python src/upload_to_google_sheets.py
```

Detailed setup instructions are available in:

```text
docs/INSTALLATION.md
```

## Automation

Once configured, the pipeline runs automatically through GitHub Actions.

Every month it:

```text
Update ENTSO-E data
        ↓
Update Google Drive archive
        ↓
Rebuild analytical datasets
        ↓
Update Google Sheets
```

No manual exports are required after the initial setup.
