#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
echo "== title cleaning =="
python3 test_title.py
echo "== title rematch / safe pick =="
python3 test_rematch.py
echo "== TMDB language fallback / alt titles =="
python3 test_tmdb_fallback.py
echo "== compact customer cache =="
python3 test_client_export.py
echo "== status.json =="
python3 test_status.py
echo "== sync (mock only) =="
python3 test_sync.py
echo "== git add status.json =="
bash ./test_commit_add.sh
echo "== external EPG (epg_build, fixtures only) =="
python3 test_epg.py
echo "== sport.json (fixtures only) =="
python3 test_sport.py
echo "== adult covers TPDB (mocked API) =="
python3 test_adult_tpdb.py
echo "== adult covers StashDB fallback (mocked API) =="
python3 test_adult_stashdb.py
echo "== adult names: cleaning, variants, strict acceptance, one-time retry (mocked API) =="
python3 test_adult_names.py
echo "== adult names round 2 (clean=3) =="
python3 test_adult_round2.py
echo "== adult cover fallbacks: performer photo + TMDB adult (mocked API) =="
python3 test_adult_cover_fallback.py
echo "== adult covers: FansDB time cap, fallbacks still run (mocked API) =="
python3 test_fansdb_time_cap.py
echo "== adult job: commit/push robustness (local git only) =="
bash ./test_git_publish.sh
echo "== adult job: workflow structure =="
python3 test_workflow_adult.py
echo "== recent covers feed for the Manager (fixtures only) =="
python3 test_recent_covers.py
echo "ALL OK"
