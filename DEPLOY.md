# Putting the dashboard online (Streamlit Community Cloud, free)

1. On github.com, create a new **public** repository (for example `winning-bad-weather`). Leave it empty.
2. On the new repo's page click **uploading an existing file**, drag in everything in this folder
   (including the hidden `.streamlit` folder: on a Mac press Cmd+Shift+. in Finder to see it), and commit.
3. Go to https://share.streamlit.io, sign in with GitHub, click **Create app** → **Deploy a public app from GitHub**.
   Repository: your new repo · Branch: `main` · Main file path: `dashboard/app.py`. Click **Deploy**.
4. The first start takes a few minutes: Streamlit installs `requirements.txt`, then the app builds
   `data/warehouse.duckdb` from `cloud_data/` (about 10 seconds) and runs the matched rain comparison
   (about 20 seconds). After that it opens in a few seconds. Copy the app's URL (….streamlit.app).

`cloud_data/` is a Parquet snapshot of the gold layer: every dimension, `gold.fact_zone_hour` (all 104M trips summed
by zone and hour), the control tables and the department marts. `gold.fact_trip` is left empty because the full
warehouse is 9 GB. Rebuild the snapshot from a full warehouse with `python3 -m pipeline.cloud_db export`.
