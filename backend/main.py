# AskMiro OS Backend
# FastAPI server starter

from fastapi import FastAPI

app = FastAPI()

@app.get("/")
def root():
    return {"message": "AskMiro OS backend running"}

@app.get("/health")
def health():
    return {"status": "ok"}
