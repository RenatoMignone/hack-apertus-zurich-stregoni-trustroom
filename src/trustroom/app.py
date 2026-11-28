"""FastAPI entry point for the TrustRoom iframe and API."""

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .assistant import chat
from .assistant.model import LLM_BASE_URL, LLM_NAME
from .documents import uploads
from .tax import export, letters, table_export
from .web import feedback, privacy, reminders, support, widgets


STATIC = Path(__file__).parent / "web" / "static"

from . import deps

deps.ensure_in_background()   # new pinned packages after `git pull` (no rebuild needed); AUTO_INSTALL_DEPS=0 turns it off
app = FastAPI(title="TrustRoom Stregoni")
if (STATIC / "fixtures").is_dir():
    app.mount("/fixtures", StaticFiles(directory=STATIC / "fixtures"), name="fixtures")
app.include_router(export.router)
app.include_router(table_export.router)
app.include_router(letters.router)
app.include_router(uploads.router)
app.include_router(chat.router)
app.include_router(widgets.router)
app.include_router(support.router)
app.include_router(feedback.router)
app.include_router(reminders.router)
app.include_router(privacy.router)


def _code_version() -> str:
    """Fingerprint of the code the server is RUNNING (not of the files on disk): compare it between machines to see
    whether a restart is needed after git pull."""
    import hashlib
    from pathlib import Path
    h = hashlib.sha256()
    for f in sorted(Path(__file__).parent.rglob("*.py")):
        if "tests" not in f.parts:
            h.update(f.read_bytes().replace(b"\r\n", b"\n"))   # same value on Windows (CRLF checkouts)
    return h.hexdigest()[:8]


_CODE_AT_START = _code_version()   # computed when the server starts: the code that is actually running


@app.get("/api/health")
async def health() -> dict:
    from trustroom.assistant.model import LLM_API_KEY
    key = LLM_API_KEY not in ("", "none")
    return {"ok": key, "model": LLM_NAME, "llm": LLM_BASE_URL, "api_key_set": key, "code": _CODE_AT_START}


@app.get("/")
def index() -> FileResponse:
    f = STATIC / "index.html"
    if not f.exists():
        f = Path(__file__).resolve().parents[2] / "starter" / "example-trustroom" / "index.html"
    # the page changes with every `git pull`: the browser revalidates it each time instead of showing a cached old version
    return FileResponse(f, headers={"Cache-Control": "no-cache"})
