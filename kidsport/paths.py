from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = ROOT / "schema" / "feed.schema.json"
SOURCES_DIR = ROOT / "sources"
DATA_DIR = ROOT / "data"
ACTIVITIES_DIR = DATA_DIR / "activities"
CITIES_FILE = DATA_DIR / "cities.json"
SPORTS_FILE = DATA_DIR / "sports.json"
META_FILE = DATA_DIR / "feed-meta.json"
KEYS_DIR = ROOT / "keys"
SNAPSHOTS_DIR = ROOT / "snapshots"
CANDIDATES_DIR = ROOT / "candidates"
DIST_DIR = ROOT / "dist"
REVIEW_FILE = DATA_DIR / "review-queue.json"
BREAKS_FILE = DATA_DIR / "school-breaks.json"
