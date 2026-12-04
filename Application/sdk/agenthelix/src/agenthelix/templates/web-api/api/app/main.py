import logging
import os

from fastapi import FastAPI

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "info").upper())  # rule 6: stdout
log = logging.getLogger("api")

app = FastAPI(title="__APP__")


@app.get("/health")  # checked by the platform directly, so it stays outside /api
def health():
    return {"status": "ok"}


@app.get("/api/hello")  # the service receives the full path under its route
def hello(name: str = "world"):
    log.info("hello %s", name)
    return {"message": f"Hello, {name}, from __APP__ on Agent Helix"}
