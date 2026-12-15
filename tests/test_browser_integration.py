from __future__ import annotations

import json
import sqlite3
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote
from urllib.request import urlopen

from PIL import Image

from vibesorter.browser.server import create_app


def test_browser_end_to_end_with_real_local_images(tmp_path: Path):
    library = tmp_path / "library"
    library.mkdir()
    images = []
    for index, color in enumerate(((20, 30, 50), (180, 80, 40), (220, 220, 220))):
        path = library / f"image-{index}.png"
        Image.new("RGB", (32, 32), color).save(path)
        images.append(path)

    db = tmp_path / "analysis.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE images (path TEXT PRIMARY KEY, size INTEGER, mtime_ns INTEGER, features TEXT, scores TEXT)")
        for index, path in enumerate(images):
            scores = [
                {"name": "Dark / Moody" if index == 0 else "Red / Warm" if index == 1 else "Black & White", "score": 0.82},
                {"name": "Retro Blue", "score": 0.60},
            ]
            conn.execute(
                "INSERT INTO images VALUES (?, ?, ?, ?, ?)",
                (str(path), path.stat().st_size, path.stat().st_mtime_ns, json.dumps({"brightness": index / 10}), json.dumps(scores)),
            )
        conn.commit()

    server = ThreadingHTTPServer(("127.0.0.1", 0), create_app(db))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with urlopen(f"{base}/api/status", timeout=3) as response:
            status = json.load(response)
        assert status["state"] == "ready"
        assert status["count"] == 3

        with urlopen(f"{base}/api/images?limit=2&page=1", timeout=3) as response:
            payload = json.load(response)
        assert payload["total"] == 3
        assert len(payload["items"]) == 2
        assert payload["items"][0]["path"] == str(images[0])

        with urlopen(f"{base}/api/image?path={quote(str(images[0]))}", timeout=3) as response:
            body = response.read()
            content_type = response.headers["Content-Type"]
        assert body == images[0].read_bytes()
        assert content_type.startswith("image/png")

        with urlopen(f"{base}/api/image-details?path={quote(str(images[1]))}", timeout=3) as response:
            detail = json.load(response)
        assert detail["path"] == str(images[1])
        assert detail["vibe"] == "Red / Warm"
        assert detail["scores"][1]["name"] == "Retro Blue"
        assert detail["file"]["exists"] is True

        with urlopen(f"{base}/", timeout=3) as response:
            page = response.read().decode("utf-8")
        assert "VibeSorter" in page
        assert "loading='lazy'" in page
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
        assert not thread.is_alive()


def test_browser_personal_corrections_are_local_persistent_undoable_and_clearable(tmp_path: Path):
    import json
    from urllib.request import Request, urlopen

    image = tmp_path / "photo.png"
    Image.new("RGB", (24, 24), (20, 40, 180)).save(image)
    db = tmp_path / "analysis.db"
    with sqlite3.connect(db) as conn:
        conn.execute(
            "CREATE TABLE images (path TEXT PRIMARY KEY, size INTEGER, mtime_ns INTEGER, features TEXT, scores TEXT)"
        )
        conn.execute(
            "INSERT INTO images VALUES (?, ?, ?, ?, ?)",
            (
                str(image), image.stat().st_size, image.stat().st_mtime_ns, "{}",
                json.dumps([{"name": "retro", "score": 0.82}, {"name": "dreamy", "score": 0.60}]),
            ),
        )
        conn.commit()

    server = ThreadingHTTPServer(("127.0.0.1", 0), create_app(db))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    def post(route: str, payload: dict | None = None):
        request = Request(
            f"{base}{route}",
            data=json.dumps(payload or {}).encode(),
            headers={"Content-Type": "application/json", "Origin": base},
            method="POST",
        )
        with urlopen(request, timeout=3) as response:
            return json.load(response)

    try:
        saved = post("/api/corrections", {
            "path": str(image), "suggested_label": "retro", "verdict": "incorrect"
        })
        assert saved["ok"] is True
        assert saved["local_only"] is True

        with urlopen(f"{base}/api/preferences", timeout=3) as response:
            preferences = json.load(response)
        assert preferences["local_only"] is True
        assert len(preferences["corrections"]) == 1
        assert preferences["adjustments"]["retro"] == -0.015

        with urlopen(f"{base}/api/image-details?path={quote(str(image))}", timeout=3) as response:
            detail = json.load(response)
        assert detail["correction"]["verdict"] == "incorrect"
        assert detail["personalized"] is True

        assert post("/api/corrections/undo")["undone"] is True
        with urlopen(f"{base}/api/preferences", timeout=3) as response:
            assert json.load(response)["corrections"] == []

        post("/api/corrections", {
            "path": str(image), "suggested_label": "retro", "verdict": "correct"
        })
        assert post("/api/corrections/clear")["cleared"] == 1
        with urlopen(f"{base}/api/preferences", timeout=3) as response:
            assert json.load(response)["adjustments"] == {}
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
        assert not thread.is_alive()



def test_desktop_embedded_browser_contract_is_served_by_local_backend(tmp_path: Path):
    """The same root page used by the Tauri iframe must expose its browser API."""
    db = tmp_path / "analysis.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE images (path TEXT PRIMARY KEY, size INTEGER, mtime_ns INTEGER, features TEXT, scores TEXT)")
        conn.commit()

    server = ThreadingHTTPServer(("127.0.0.1", 0), create_app(db, allow_embedding=True))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with urlopen(base + "/", timeout=3) as response:
            page = response.read().decode("utf-8")
            assert response.status == 200
            assert "VibeSorter Browser" in page
            assert "fetchJson" in page
            assert 'id=\'detail-title\'' in page
            assert 'aria-modal=\'true\'' in page
            assert "api/images" in page

            policy = response.headers["Content-Security-Policy"]
            assert "frame-ancestors tauri://localhost http://tauri.localhost" in policy
            assert response.headers["Cross-Origin-Resource-Policy"] == "cross-origin"

        with urlopen(base + "/api/status", timeout=3) as response:
            status = json.load(response)
        assert status["state"] == "empty"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
        assert not thread.is_alive()
