import logging
import os

from fastapi import FastAPI

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "info").upper())  # rule 6: stdout
log = logging.getLogger("api")

app = FastAPI(title="__APP__")


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/hello")
def hello(name: str = "world"):
    log.info("hello %s", name)
    return {"message": f"Hello, {name}, from __APP__ on Agent Helix"}
