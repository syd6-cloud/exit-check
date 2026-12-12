"""Exit Check web view.  Run:  uvicorn app:app --port 8000   then open http://127.0.0.1:8000"""
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse

from exitcheck_core import ApiError, check_wallet

app = FastAPI(title="Exit Check")
INDEX = (Path(__file__).parent / "static" / "index.html").read_text()


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return INDEX


@app.get("/api/check")
def api_check(wallet: str = Query(..., min_length=32, max_length=44), max: int = Query(25, ge=1, le=60)):
    try:
        return check_wallet(wallet.strip(), max_tokens=max)
    except ApiError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:  # keep the page alive on unexpected errors
        raise HTTPException(status_code=502, detail=f"Upstream error: {type(e).__name__}")
