#!/usr/bin/env bash
# exit on error
set -o errexit

pip install -r requirements.txt

# Initialize DB (This runs your python code to create the tables)
python -c "from app import app, db; with app.app_context(): db.create_all()"