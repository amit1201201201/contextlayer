"""__APP__: answers questions from a knowledge base, with its sources.

POST /ask {"question": "..."} -> {"answer": "...", "sources": [{"text", "score", "metadata"}]}

Every step goes through the platform: the guardrail (when RAG_GUARDRAIL names one), the search of the bound
knowledge base (the platform picks the index, namespace and embedding), and the model. Each is a span on the app
page's Traces tab.
"""
import logging
import os

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from agenthelix import guardrails, llm, retrieval, trace

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "info").upper())  # rule 6: stdout
log = logging.getLogger("api")

app = FastAPI(title="__APP__")
KNOWLEDGE_BASE = os.environ.get("RAG_KNOWLEDGE_BASE", "hr/handbook")
GUARDRAIL = os.environ.get("RAG_GUARDRAIL") or None
PROMPT = ("Answer the question using only the numbered passages below. Cite them like [1]. If they do not answer "
          "it, say you don't know.\n\n{passages}\n\nQuestion: {question}")


class Question(BaseModel):
    question: str
    k: int = 5


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/ask")
def ask(body: Question):
    with trace.span("ask", kind="chain", input=body.question) as span:
        question = body.question
        if GUARDRAIL:
            check = guardrails.check(question, guardrail=GUARDRAIL)
            if check.blocked:
                raise HTTPException(400, "That question can't be answered here.")
            question = check.text
        hits = retrieval.search(KNOWLEDGE_BASE, question, k=body.k)
        passages = "\n\n".join(f"[{i}] {h['text']}" for i, h in enumerate(hits, 1)) or "(nothing found)"
        answer = llm.chat(PROMPT.format(passages=passages, question=question)).text
        if GUARDRAIL:
            check = guardrails.check(answer, guardrail=GUARDRAIL)
            answer = "I can't share that answer." if check.blocked else check.text
        span.output = answer
    log.info("answered from %d passages", len(hits))
    return {"answer": answer, "sources": hits}
