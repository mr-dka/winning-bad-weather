#!/bin/bash
# Starts the Winning Bad Weather dashboard and opens it in your browser.
cd "$(dirname "$0")"
./.venv/bin/streamlit run dashboard/app.py
