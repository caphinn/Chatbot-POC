"""Entry point for the chatbot server (use this on Windows).

psycopg's async API cannot run on Windows' default ProactorEventLoop, so select the SelectorEventLoop BEFORE uvicorn
creates its loop. Do not add `reload=True` (the reloader spawns a child that sets its own loop). uvicorn >= 0.36 ignores the policy
unless loop="none" is passed (see below).

  python run_app.py            # chatbot on :8000
  python -m uvicorn gov_service.main:app --port 8081      # Governed API stand-in (unless GOVERNED_MODE=inprocess)
"""
import asyncio
import os
import sys

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

import uvicorn  # noqa: E402

if __name__ == "__main__":
    # loop="none": uvicorn >= 0.36 picks its own loop factory (ProactorEventLoop on Windows) and ignores the policy set
    # above; "none" makes it fall back to asyncio.run() which honours the policy (verified on uvicorn 0.56).
    uvicorn.run("app.main:app", host=os.getenv("HOST", "127.0.0.1"), port=int(os.getenv("PORT", "8000")), loop="none")
