#!/usr/bin/env bash
set -e
conda env update -f environment.yml || conda env create -f environment.yml
conda activate d52
[ -f .env ] || cp .env.example .env
mkdir -p outputs
python app.py
