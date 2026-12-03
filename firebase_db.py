"""
firebase_db.py
Initializes the Firebase Admin SDK and exposes a shared Firestore client,
plus small helpers used throughout the route modules so every blueprint
talks to Firestore the same way.
"""
import os
import time
import threading
import firebase_admin
from firebase_admin import credentials, firestore
from google.cloud.firestore_v1 import FieldFilter

_app = None
db = None


def init_firebase():
    """Call once, from create_app(). Safe to call multiple times (no-op after first)."""
    global _app, db
    if _app is not None:
        return db

    cred_path = os.environ.get('FIREBASE_CREDENTIALS', 'serviceAccountKey.json')
    project_id = os.environ.get('FIREBASE_PROJECT_ID')  # optional, read from key file if omitted

    if os.path.exists(cred_path):
        cred = credentials.Certificate(cred_path)
        _app = firebase_admin.initialize_app(cred, {'projectId': project_id} if project_id else None)
    else:
        # Falls back to Application Default Credentials (e.g. on Cloud Run / GCE,
        # or `gcloud auth application-default login` in local dev).
        _app = firebase_admin.initialize_app(options={'projectId': project_id} if project_id else None)

    db = firestore.client()
    return db


def doc_to_dict(doc):
    """Convert a Firestore DocumentSnapshot into a plain dict with its id included."""
    if doc is None or not doc.exists:
        return None
    data = doc.to_dict() or {}
    data['id'] = doc.id
    return data


def docs_to_list(docs):
    return [doc_to_dict(d) for d in docs]


def next_sequence(counter_name: str, start_at: int = 0) -> int:
    """
    Atomically increments and returns the next integer in a named sequence,
    stored in the 'counters' collection. Replaces MySQL's bill_counter table
    and AUTO_INCREMENT-style needs for human-readable bill numbers.
    """
    ref = db.collection('counters').document(counter_name)

    @firestore.transactional
    def _increment(transaction):
        snapshot = ref.get(transaction=transaction)
        current = snapshot.get('last_number') if snapshot.exists else start_at
        current = current or start_at
        new_value = current + 1
        transaction.set(ref, {'last_number': new_value}, merge=True)
        return new_value

    transaction = db.transaction()
    return _increment(transaction)


def peek_sequence(counter_name: str, start_at: int = 0) -> int:
    """Read the next value WITHOUT incrementing (for display only)."""
    snap = db.collection('counters').document(counter_name).get()
    current = snap.get('last_number') if snap.exists else start_at
    current = current or start_at
    return current + 1


# ---------------------------------------------------------------------------
# Firestore read cache
# ---------------------------------------------------------------------------
# Full collection scans are expensive. Cache them for a longer, configurable
# period and ensure concurrent requests in the same process do not launch the
# same scan simultaneously. A stale cached copy is served if Firestore returns
# a transient quota/rate-limit error, so read-only pages can remain available.
# Writes still call invalidate_cache() to make changes visible on the next read.
# ---------------------------------------------------------------------------
CACHE_TTL_SECONDS = max(60, int(os.environ.get('FIRESTORE_CACHE_TTL_SECONDS', '600')))
_collection_cache = {}  # collection_name -> (fetched_at, list_of_dicts)
_collection_locks = {}
_cache_guard = threading.Lock()


def _collection_lock(collection_name):
    with _cache_guard:
        return _collection_locks.setdefault(collection_name, threading.Lock())


def cached_docs_list(collection_name: str, ttl: int = None):
    """Return cached collection documents, avoiding duplicate concurrent scans."""
    if ttl is None:
        ttl = CACHE_TTL_SECONDS
    now = time.time()
    cached = _collection_cache.get(collection_name)
    if cached and (now - cached[0]) < ttl:
        print(f"[FIRESTORE_CACHE] HIT collection={collection_name} docs={len(cached[1])}")
        return cached[1]

    # Double-check after acquiring the lock: another request may have refreshed
    # this collection while this request was waiting.
    with _collection_lock(collection_name):
        now = time.time()
        cached = _collection_cache.get(collection_name)
        if cached and (now - cached[0]) < ttl:
            print(f"[FIRESTORE_CACHE] HIT_AFTER_LOCK collection={collection_name} docs={len(cached[1])}")
            return cached[1]
        started = time.time()
        print(f"[FIRESTORE_CACHE] MISS_FULL_SCAN collection={collection_name}")
        try:
            docs = docs_to_list(db.collection(collection_name).stream())
            elapsed = time.time() - started
            _collection_cache[collection_name] = (time.time(), docs)
            print(f"[FIRESTORE_CACHE] REFRESHED collection={collection_name} docs={len(docs)} seconds={elapsed:.2f}")
            return docs
        except Exception as exc:
            # Never hide a first-load failure. If a previous snapshot exists,
            # serve it during a transient Firestore outage/throttle.
            if cached:
                print(f"[WARN] Firestore read failed for {collection_name}; serving cached snapshot: {exc}")
                return cached[1]
            raise


def invalidate_cache(collection_name: str):
    """Invalidate after a successful write; next read refreshes the collection."""
    with _cache_guard:
        existed = _collection_cache.pop(collection_name, None) is not None
    print(f"[FIRESTORE_CACHE] INVALIDATE collection={collection_name} had_cache={existed}")
